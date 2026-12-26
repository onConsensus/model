"""`oc sandbox`."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from oc.core.canonical import load_file
from oc.core.cli import OK, REFUSED, emit
from oc.core.errors import OcError
from oc.core.extensions import Command
from oc.sandbox.boundary import Layout, tree_digest
from oc.sandbox.commands import CommandPolicy, CommandSpec
from oc.sandbox.jobs import run_job
from oc.sandbox.workers import GUARANTEES, NamespaceBackend

PYTHON = os.path.realpath(sys.executable)

# The commands `oc sandbox run` offers. All of them only test. Add one here in a
# reviewed change; a task, a document or a model cannot.
DEFAULT_POLICY = CommandPolicy(
    [
        CommandSpec(
            "python.unittest",
            (PYTHON, "-m", "unittest", "discover", "-s", "{tests}"),
            {"tests": "path"},
        ),
    ]
)


def _configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("probe", help="test this machine's isolation from inside a worker")
    digest = actions.add_parser("tree-digest", help="digest of a source directory")
    digest.add_argument("directory", type=Path)
    run = actions.add_parser("run", help="run a test job in a disposable worker")
    run.add_argument("job", type=Path)
    for name in ("source", "scratch", "artifacts", "state"):
        run.add_argument(f"--{name}", type=Path, required=True)


def _run(args: argparse.Namespace) -> int:
    if args.action == "tree-digest":
        emit({"digest": tree_digest(args.directory)})
        return OK
    backend = NamespaceBackend()
    if args.action == "probe":
        try:
            shown, detail = backend.probe(), ""
        except OcError as error:
            shown, detail = frozenset(), error.detail
        missing = sorted(GUARANTEES - shown)
        emit({"backend": backend.id, "shown": sorted(shown), "missing": missing, "detail": detail})
        return REFUSED if missing else OK
    layout = Layout(
        *(getattr(args, name).absolute() for name in ("source", "scratch", "artifacts", "state"))
    )
    receipt = run_job(load_file(args.job), layout=layout, policy=DEFAULT_POLICY, backend=backend)
    emit(receipt)
    return OK if receipt["status"] == "COMPLETED" else REFUSED


COMMANDS = (Command("sandbox", "run checks in disposable workers", _configure, _run),)
