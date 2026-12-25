"""Registration of the review area."""

from __future__ import annotations

import argparse
from pathlib import Path

from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, emit
from oc.core.extensions import Command, Extension, Tool
from oc.review.ledger import ReviewLedger
from oc.review.reasons import ReviewReason


def _configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("ledger", type=Path)
    parser.add_argument("--as-of", required=True, help="UTC time, for example 2026-01-15T12:00:00Z")


def _run(args: argparse.Namespace) -> int:
    requirements = ReviewLedger(load_file(args.ledger)).requirements(args.as_of)
    emit({"as_of": args.as_of, "requirements": [item.to_dict() for item in requirements]})
    return OK if all(item.state == "APPROVED" for item in requirements) else NO_DECISION


EXTENSION = Extension(
    area="review",
    tools=(Tool("review.pending", "read", "List required human decisions and their state"),),
    commands=(Command("reviews", "list required human decisions", _configure, _run),),
    reasons=ReviewReason,
    issues=(6,),
)
