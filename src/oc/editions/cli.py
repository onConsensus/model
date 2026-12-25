"""`oc edition`: trace an edition and explain the publication workflows."""

from __future__ import annotations

import argparse
from pathlib import Path

from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, REFUSED, emit
from oc.core.extensions import Command
from oc.editions.decisions import SnapshotRegistry
from oc.editions.trace import LABELS, trace_edition
from oc.editions.workflows import workflow_map
from oc.manifest.records import DirectoryFiles


def _configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    trace = actions.add_parser("trace", help="trace one edition at a given time")
    trace.add_argument("root", type=Path, help="checkout of the website")
    trace.add_argument("study")
    trace.add_argument("--version", required=True)
    trace.add_argument("--as-of", required=True, help="UTC time, such as 2026-01-31T00:00:00Z")
    trace.add_argument("--observations", type=Path, help="what was seen on GitHub and the site")
    trace.add_argument("--decisions", type=Path, help="recorded human decisions")
    trace.add_argument("--label", choices=LABELS, help="check a status shown to readers")
    workflows = actions.add_parser("workflows", help="explain the release steps; starts nothing")
    workflows.add_argument("root", type=Path)


def _run(args: argparse.Namespace) -> int:
    files = DirectoryFiles(args.root)
    if args.action == "workflows":
        report = workflow_map(files)
    else:
        report = trace_edition(
            files,
            args.study,
            args.version,
            as_of=args.as_of,
            observations=load_file(args.observations) if args.observations else None,
            registry=SnapshotRegistry.load(args.decisions) if args.decisions else None,
            label=args.label,
        )
    emit(report)
    return {"PASS": OK, "FAIL": REFUSED}.get(report["verdict"], NO_DECISION)


COMMANDS = (Command("edition", "trace a research edition and its status", _configure, _run),)
