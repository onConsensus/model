"""`oc edition`: trace an edition and explain the publication workflows."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, REFUSED, emit
from oc.core.extensions import Command
from oc.core.interfaces import ReviewRegistry
from oc.editions.decisions import SnapshotRegistry
from oc.editions.trace import LABELS, trace_edition
from oc.editions.workflows import workflow_map
from oc.manifest.records import DirectoryFiles, EvidenceFiles, GitFiles
from oc.review.ledger import ReviewLedger


def _configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    trace = actions.add_parser("trace", help="trace one edition at a given time")
    _configure_trace(trace)
    workflows = actions.add_parser("workflows", help="explain the release steps; starts nothing")
    workflows.add_argument("root", type=Path)
    workflows.add_argument("--revision", help="exact commit from a local Git repository")


def _configure_trace(trace: argparse.ArgumentParser) -> None:
    trace.add_argument("root", type=Path, help="checkout of the website")
    trace.add_argument("study")
    trace.add_argument("--version", required=True)
    trace.add_argument("--as-of", required=True, help="UTC time, such as 2026-01-31T00:00:00Z")
    trace.add_argument("--observations", type=Path, help="what was seen on GitHub and the site")
    decisions = trace.add_mutually_exclusive_group()
    decisions.add_argument("--decisions", type=Path, help="recorded decision snapshot")
    decisions.add_argument("--reviews", type=Path, help="review ledger for this edition")
    trace.add_argument("--revision", help="exact commit from a local Git repository")
    trace.add_argument("--provenance", action="store_true", help="include typed lineage edges")
    trace.add_argument("--label", choices=LABELS, help="check a status shown to readers")


def _run(args: argparse.Namespace) -> int:
    if args.action == "trace":
        return _run_trace(args)
    files = _files(args)
    return _emit(workflow_map(files))


def _files(args: argparse.Namespace) -> EvidenceFiles:
    return GitFiles(args.root, args.revision) if args.revision else DirectoryFiles(args.root)


def _run_trace(args: argparse.Namespace) -> int:
    registry: ReviewRegistry | None = None
    if args.reviews:
        registry = ReviewLedger(load_file(args.reviews))
    elif args.decisions:
        registry = SnapshotRegistry.load(args.decisions)
    return _emit(
        trace_edition(
            _files(args),
            args.study,
            args.version,
            as_of=args.as_of,
            observations=load_file(args.observations) if args.observations else None,
            registry=registry,
            label=args.label,
            include_provenance=args.provenance,
        )
    )


def _emit(report: dict[str, Any]) -> int:
    emit(report)
    return {"PASS": OK, "FAIL": REFUSED}.get(report["verdict"], NO_DECISION)


COMMANDS = (
    Command("edition", "trace a research edition and its status", _configure, _run),
    Command(
        "edition-trace",
        "trace a research edition at a recorded revision",
        _configure_trace,
        _run_trace,
    ),
)
