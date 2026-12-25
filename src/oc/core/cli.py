"""The `oc` command line.

Standard output is always one deterministic JSON document. Exit codes:
0 success, 2 usage error, 3 refused input, 4 no decision, 5 denied by policy.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from oc.core.canonical import digest_bytes, digest_object, load_file, pretty
from oc.core.contracts import Decision, Receipt, SourceRef, Status, Task, check_version
from oc.core.errors import OcError
from oc.core.explain import explain
from oc.core.extensions import Command, extensions, known_tools
from oc.core.offline import DirectoryResolver, RecordClaims, SnapshotPolicy
from oc.core.schema import list_contracts, validate

OK, USAGE, REFUSED, NO_DECISION, DENIED = 0, 2, 3, 4, 5
EXIT_FOR_STATUS = {
    Status.ANSWERED: OK,
    Status.NO_DECISION: NO_DECISION,
    Status.DENIED: DENIED,
    Status.FAILED: REFUSED,
    Status.CANCELLED: NO_DECISION,
}


def emit(value: Any) -> None:
    sys.stdout.write(pretty(value))


def _digest_task(data: Any) -> str:
    return Task.from_dict(data, known_tools=known_tools()).digest


def _digest_decision(data: Any) -> str:
    return digest_object("decision", Decision.from_dict(data).to_dict())


def _digest_source(data: Any) -> str:
    return digest_object("source_ref", SourceRef.from_dict(data).to_dict())


def _digest_receipt(data: Any) -> str:
    return Receipt.from_dict(data).digest


# Contracts with rules beyond their schema. Any other contract gets the schema check.
_CHECKED: dict[str, Callable[[Any], str]] = {
    "core/task": _digest_task,
    "core/source_ref": _digest_source,
    "core/decision": _digest_decision,
    "core/receipt": _digest_receipt,
}


def _configure_validate(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("file", type=Path)
    parser.add_argument(
        "--contract",
        default="core/task",
        help="<area>/<contract>, for example core/receipt (default: core/task)",
    )


def _run_validate(args: argparse.Namespace) -> int:
    data = load_file(args.file)
    check = _CHECKED.get(args.contract)
    if check is not None:
        digest = check(data)
    else:
        name = f"v1/{args.contract}.schema.json"
        if name in list_contracts() and isinstance(data, dict) and "schema_version" in data:
            check_version(data)
        validate(data, name)
        digest = digest_object(args.contract.replace("/", "."), data)
    emit({"contract": args.contract, "digest": digest, "valid": True})
    return OK


def _configure_explain(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "bundle", type=Path, help="directory holding task.json, policy.json and the sources"
    )


def _run_explain(args: argparse.Namespace) -> int:
    task = Task.from_dict(load_file(args.bundle / "task.json"), known_tools=known_tools())
    receipt = explain(
        task,
        DirectoryResolver(args.bundle),
        SnapshotPolicy.load(args.bundle / "policy.json"),
        lambda reader: RecordClaims(task, reader),
    )
    emit(receipt.to_dict())
    return EXIT_FOR_STATUS[receipt.status]


def _configure_digest(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("file", type=Path)


def _run_digest(args: argparse.Namespace) -> int:
    emit({"digest": digest_bytes(args.file.read_bytes())})
    return OK


def _run_info(_: argparse.Namespace) -> int:
    emit(
        {
            "contracts": list_contracts(),
            "extensions": [
                {
                    "area": extension.area,
                    "commands": sorted(command.name for command in extension.commands),
                    "issues": list(extension.issues),
                    "tools": [
                        {"name": t.name, "effect": t.effect, "summary": t.summary}
                        for t in sorted(extension.tools, key=lambda t: t.name)
                    ],
                }
                for extension in extensions()
            ],
        }
    )
    return OK


COMMANDS = (
    Command("validate", "check a document against a contract", _configure_validate, _run_validate),
    Command("explain", "explain the claim in a local bundle", _configure_explain, _run_explain),
    Command("digest", "print the digest of a file's exact bytes", _configure_digest, _run_digest),
    Command("info", "list contracts, tools and extensions", lambda _: None, _run_info),
)


def main(argv: Sequence[str] | None = None) -> int:
    try:
        parser = argparse.ArgumentParser(prog="oc", description=__doc__)
        subparsers = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
        for extension in extensions():
            for command in extension.commands:
                sub = subparsers.add_parser(command.name, help=command.help)
                command.configure(sub)
                sub.set_defaults(_run=command.run)
        args = parser.parse_args(argv)
        code: int = args._run(args)
        return code
    except OcError as error:
        emit({"error": error.to_dict(), "valid": False})
        return REFUSED
    except OSError as error:
        emit({"error": {"code": "SOURCE_MISSING", "detail": error.strerror or "", "where": ""}})
        return REFUSED
