"""`oc corrections`."""

from __future__ import annotations

import argparse
from pathlib import Path

from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, emit
from oc.core.extensions import Command
from oc.corrections.connect import site_nodes
from oc.corrections.impact import impact, public_view
from oc.corrections.log import Record
from oc.index.cli import add_repository, open_site
from oc.review.ledger import ReviewLedger


def _configure(parser: argparse.ArgumentParser) -> None:
    kinds = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    one = kinds.add_parser("impact", help="private report of what a change affects")
    one.add_argument("record", type=Path)
    one.add_argument("--as-of", required=True)
    one.add_argument("--known-at", help="use only what was recorded by then; default --as-of")
    one.add_argument("--since", help="only events recorded after this time")
    one.add_argument("--review-ledger", type=Path, help="local review ledger for exact decisions")
    seen = kinds.add_parser("public", help="what readers may know")
    seen.add_argument("record", type=Path)
    seen.add_argument("--as-of", required=True)
    seen.add_argument("--review-ledger", type=Path, help="local review ledger for exact decisions")
    site = kinds.add_parser("nodes", help="list the publication as a record without events")
    add_repository(site)
    site.add_argument("--as-of", required=True)


def _run(args: argparse.Namespace) -> int:
    if args.action == "nodes":
        nodes = site_nodes(open_site(args), args.as_of)
        document = {"schema_version": "1.0", "nodes": nodes, "events": [], "decisions": [],
                    "completions": []}  # fmt: skip
        Record(document)
        emit(document)
        return OK
    record = Record(load_file(args.record))
    ledger = ReviewLedger(load_file(args.review_ledger)) if args.review_ledger else None
    if args.action == "public":
        emit(public_view(record, args.as_of, reviews=ledger))
        return OK
    report = impact(record, args.as_of, args.known_at, since=args.since, reviews=ledger)
    emit(report)
    open_ = report["unresolved"] or any(a["state"] != "done" for a in report["actions"])
    return NO_DECISION if open_ else OK


COMMANDS = (Command("corrections", "follow a correction to what depends on it", _configure, _run),)
