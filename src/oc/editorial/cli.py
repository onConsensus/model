"""`oc editorial`."""

from __future__ import annotations

import argparse
from pathlib import Path

from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, REFUSED, emit
from oc.core.extensions import Command
from oc.core.paths import read_below
from oc.corrections.log import Record
from oc.corrections.state import Timeline
from oc.editorial.report import render, review
from oc.editorial.survey import survey
from oc.index.cli import add_repository, open_site
from oc.review.ledger import ReviewLedger


def _configure(parser: argparse.ArgumentParser) -> None:
    kinds = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    one = kinds.add_parser("review", help="show where one piece stands")
    add_repository(one)
    one.add_argument("draft", type=Path, help="the exact text under review")
    one.add_argument("piece", type=Path, help="recorded history of the piece")
    one.add_argument("--as-of", required=True)
    one.add_argument("--citations", type=Path, help="output of `oc citations check`")
    one.add_argument("--factcheck", type=Path, help="output of `oc factcheck review`")
    one.add_argument("--literature", type=Path, help="local search matrix for reading suggestions")
    one.add_argument("--technical", type=Path, help="output of `oc factcheck dossier`")
    one.add_argument("--corrections", type=Path, help="local correction and dependency record")
    one.add_argument("--review-ledger", type=Path, help="local review ledger for exact decisions")
    one.add_argument("--text", type=Path, metavar="FILE", help="also write Markdown to a new file")
    every = kinds.add_parser("survey", help="count open questions over a snapshot")
    add_repository(every)
    every.add_argument("--as-of", required=True)


def _run(args: argparse.Namespace) -> int:
    index = open_site(args)
    if args.action == "survey":
        emit(survey(index, args.as_of))
        return OK
    reviews = ReviewLedger(load_file(args.review_ledger)) if args.review_ledger else None
    corrections = (
        Timeline(Record(load_file(args.corrections)), reviews) if args.corrections else None
    )
    report = review(
        read_below(args.draft.parent, args.draft.name), args.draft.name, load_file(args.piece),
        index, args.as_of, load_file(args.citations) if args.citations else None,
        load_file(args.factcheck) if args.factcheck else None,
        reviews=reviews, corrections=corrections,
        technical=load_file(args.technical) if args.technical else None,
        literature=load_file(args.literature) if args.literature else None,
    )  # fmt: skip
    if args.text:
        with args.text.open("x", encoding="utf-8") as file:  # never replaces a file
            file.write(render(report))
    emit(report)
    if any(p["outcome"] == "FAIL" for p in report["problems"]):
        return REFUSED
    return OK if all(s["state"] == "done" for s in report["stages"]) else NO_DECISION


COMMANDS = (Command("editorial", "show where a piece stands with its editors", _configure, _run),)
