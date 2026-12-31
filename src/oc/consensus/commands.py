"""`oc consensus ...`"""

from __future__ import annotations

import argparse
from pathlib import Path

from oc.consensus.analyze import analyze
from oc.consensus.architecture import architectures
from oc.consensus.committees import audit
from oc.consensus.membership import explain_change
from oc.consensus.profiles import PROFILES, compare_protocols, protocol_index
from oc.consensus.reasons import ConsensusReason
from oc.consensus.recordings import ADAPTERS, read
from oc.consensus.trace import Trace
from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, REFUSED, emit
from oc.core.contracts import SourceRef
from oc.core.errors import OcError
from oc.core.extensions import Command
from oc.core.paths import read_below
from oc.engineering.sources import GitSource
from oc.systems.catalog import catalog


def _analyze(args: argparse.Namespace) -> int:
    result = analyze(Trace.from_dict(load_file(args.file)), catalog())
    emit(result)
    unresolved = any(result[section]["state"] == "UNRESOLVED" for section in ("safety", "finality"))
    return NO_DECISION if unresolved else OK


def _convert(args: argparse.Namespace) -> int:
    source = SourceRef.from_dict(load_file(args.source))
    if source.sensitivity != "public":
        raise OcError(
            ConsensusReason.CONSENSUS_PROVENANCE_INVALID,
            "convert requires a public source from an authorized local snapshot",
        )
    if source.revision.startswith("git:"):
        data = GitSource(args.checkout, source.revision.removeprefix("git:")).read(source.path)
    else:
        data = read_below(args.checkout, source.path)
    trace = read(args.adapter, data, source, args.case)
    Trace.from_dict(trace)
    emit(trace)
    return OK


def _profiles(_: argparse.Namespace) -> int:
    found = catalog()
    emit(
        {
            "catalog_digest": found.digest,
            "evidence_digest": found.sources.digest,
            "protocols": protocol_index(found),
            "profiles": [item.to_dict() for item in PROFILES.values()],
        }
    )
    return OK


def _change(args: argparse.Namespace) -> int:
    emit(explain_change(args.old.split(","), args.new.split(",")))
    return OK


def _compare(args: argparse.Namespace) -> int:
    emit(compare_protocols(catalog(), args.left, args.right))
    return OK


def _architecture(args: argparse.Namespace) -> int:
    found = architectures()
    if args.right is not None:
        emit(found.compare(args.left, args.right))
    else:
        items = found.items.values() if args.left is None else (found.get(args.left),)
        emit(
            {
                "schema_version": "1.0",
                "architecture_digest": found.digest,
                "profiles": [found.describe(item) for item in items],
            }
        )
    return OK


def _committee_audit(args: argparse.Namespace) -> int:
    report = audit(load_file(args.file))
    emit(report)
    return {"OBSERVATIONS_CHECKED": OK, "UNRESOLVED": NO_DECISION, "CONFLICT_OBSERVED": REFUSED}[
        report["state"]
    ]


def configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    sub = actions.add_parser("analyze", help="annotate a trace")
    sub.add_argument("file", type=Path)
    sub.set_defaults(_consensus=_analyze)
    sub = actions.add_parser("convert", help="turn a recorded result into a trace")
    sub.add_argument("adapter", choices=sorted(ADAPTERS))
    sub.add_argument("checkout", type=Path, help="local checkout that holds the recording")
    sub.add_argument("--source", type=Path, required=True, help="SourceRef of the recording")
    sub.add_argument("--case", required=True)
    sub.set_defaults(_consensus=_convert)
    sub = actions.add_parser("profiles", help="list protocols and readable traces")
    sub.set_defaults(_consensus=_profiles)
    sub = actions.add_parser("compare", help="compare two catalog cards or trace profiles")
    sub.add_argument("left")
    sub.add_argument("right")
    sub.set_defaults(_consensus=_compare)
    sub = actions.add_parser("architecture", help="compare pinned protocol and layer architectures")
    sub.add_argument("left", nargs="?")
    sub.add_argument("right", nargs="?")
    sub.set_defaults(_consensus=_architecture)
    sub = actions.add_parser("committee-audit", help="check a synthetic weighted handoff trace")
    sub.add_argument("file", type=Path)
    sub.set_defaults(_consensus=_committee_audit)
    sub = actions.add_parser("change", help="compare the majorities of two member sets")
    sub.add_argument("old", help="comma-separated members")
    sub.add_argument("new", help="comma-separated members")
    sub.set_defaults(_consensus=_change)


def run(args: argparse.Namespace) -> int:
    code: int = args._consensus(args)
    return code


COMMANDS = (Command("consensus", "explain consensus traces", configure, run),)
