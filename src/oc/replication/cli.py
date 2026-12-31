"""`oc replication`: compare recorded attempts. It runs nothing."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, REFUSED, emit
from oc.core.extensions import Command
from oc.core.interfaces import ReviewRegistry
from oc.editions.decisions import SnapshotRegistry
from oc.replication.assessment import assess
from oc.replication.compare import compare
from oc.replication.history import history
from oc.replication.lineage import lineage
from oc.review.ledger import ReviewLedger


def _configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    one = actions.add_parser("compare", help="compare one attempt with its source")
    _add_pair(one)
    one.add_argument("--protocol", type=Path)
    assessment = actions.add_parser(
        "assess", help="build a claim-scoped replication evidence matrix"
    )
    _add_pair(assessment)
    assessment.add_argument("--protocol", type=Path, required=True)
    for name in ("ledger", "edition", "claim-graph", "assessments"):
        assessment.add_argument(f"--{name}", type=Path)
    _add_review(assessment)
    every = actions.add_parser("history", help="list a source with every report about it")
    every.add_argument("source", type=Path)
    every.add_argument("reports", type=Path, nargs="*")
    every.add_argument("--request", type=Path, action="append", default=[])
    _add_review(every)
    graph = actions.add_parser("lineage", help="trace comparisons to their receipts and evidence")
    graph.add_argument("source", type=Path)
    graph.add_argument("reports", type=Path, nargs="*")


def _add_pair(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("source", type=Path, help="attempt receipt of the original run")
    parser.add_argument("request", type=Path)
    parser.add_argument("attempt", type=Path)
    parser.add_argument("--authorization", type=Path)


def _add_review(parser: argparse.ArgumentParser) -> None:
    decisions = parser.add_mutually_exclusive_group()
    decisions.add_argument("--decisions", type=Path, help="trusted snapshot of reviewed decisions")
    decisions.add_argument("--review-ledger", type=Path, help="review ledger with exact decisions")
    parser.add_argument("--as-of", required=True, help="UTC time, such as 2026-01-31T00:00:00Z")


def _registry(args: argparse.Namespace) -> ReviewRegistry | None:
    if args.review_ledger:
        return ReviewLedger(load_file(args.review_ledger))
    if args.decisions:
        return SnapshotRegistry.load(args.decisions)
    return None


def _optional(path: Path | None) -> Any:
    return load_file(path) if path is not None else None


def _run(args: argparse.Namespace) -> int:
    if args.action in ("compare", "assess"):
        source = load_file(args.source)
        request = load_file(args.request)
        attempt = load_file(args.attempt)
        allowed = _optional(args.authorization)
        protocol = _optional(args.protocol)
        if args.action == "compare":
            report = compare(source, request, attempt, allowed, protocol=protocol)
        else:
            report = assess(
                source,
                request,
                attempt,
                allowed,
                protocol=protocol,
                as_of=args.as_of,
                ledger=_optional(args.ledger),
                edition=_optional(args.edition),
                claim_graph=_optional(args.claim_graph),
                assessments=_optional(args.assessments),
                registry=_registry(args),
            )
    elif args.action == "lineage":
        report = lineage(load_file(args.source), [load_file(path) for path in args.reports])
    else:
        report = history(
            load_file(args.source),
            [load_file(path) for path in args.reports],
            as_of=args.as_of,
            requests=[load_file(path) for path in args.request],
            registry=_registry(args),
        )
    emit(report)
    return {"PASS": OK, "FAIL": REFUSED}.get(report["verdict"], NO_DECISION)


COMMANDS = (Command("replication", "compare attempts to repeat a result", _configure, _run),)
