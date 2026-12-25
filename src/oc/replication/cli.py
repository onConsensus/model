"""`oc replication`: compare recorded attempts. It runs nothing."""

from __future__ import annotations

import argparse
from pathlib import Path

from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, REFUSED, emit
from oc.core.extensions import Command
from oc.editions.decisions import SnapshotRegistry
from oc.replication.compare import compare
from oc.replication.history import history


def _configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    one = actions.add_parser("compare", help="compare one attempt with its source")
    one.add_argument("source", type=Path, help="attempt receipt of the original run")
    one.add_argument("request", type=Path)
    one.add_argument("attempt", type=Path)
    one.add_argument("--authorization", type=Path)
    every = actions.add_parser("history", help="list a source with every report about it")
    every.add_argument("source", type=Path)
    every.add_argument("reports", type=Path, nargs="*")
    every.add_argument("--request", type=Path, action="append", default=[])
    every.add_argument("--decisions", type=Path, help="recorded human decisions")
    every.add_argument("--as-of", required=True, help="UTC time, such as 2026-01-31T00:00:00Z")


def _run(args: argparse.Namespace) -> int:
    if args.action == "compare":
        allowed = load_file(args.authorization) if args.authorization else None
        report = compare(
            load_file(args.source), load_file(args.request), load_file(args.attempt), allowed
        )
    else:
        report = history(
            load_file(args.source),
            [load_file(path) for path in args.reports],
            as_of=args.as_of,
            requests=[load_file(path) for path in args.request],
            registry=SnapshotRegistry.load(args.decisions) if args.decisions else None,
        )
    emit(report)
    return {"PASS": OK, "FAIL": REFUSED}.get(report["verdict"], NO_DECISION)


COMMANDS = (Command("replication", "compare attempts to repeat a result", _configure, _run),)
