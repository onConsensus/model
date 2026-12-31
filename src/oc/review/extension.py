"""Registration of the review area."""

from __future__ import annotations

import argparse
from pathlib import Path

from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, emit
from oc.core.contracts import SCHEMA_VERSION
from oc.core.extensions import Command, Extension, Tool
from oc.core.schema import validate
from oc.review.ledger import ReviewLedger
from oc.review.reasons import ReviewReason


def _configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("ledger", type=Path)
    parser.add_argument("--as-of", required=True, help="UTC time, for example 2026-01-15T12:00:00Z")
    parser.add_argument("--head", help="expected digest of the final ledger entry")


def _run(args: argparse.Namespace) -> int:
    ledger = ReviewLedger(load_file(args.ledger), expected_head=args.head)
    requirements = ledger.requirements(args.as_of)
    result = {
        "schema_version": SCHEMA_VERSION,
        "as_of": args.as_of,
        "ledger_head": ledger.head,
        "requirements": [item.to_dict() for item in requirements],
    }
    validate(result, "v1/review/requirements.schema.json")
    emit(result)
    return (
        OK
        if requirements and all(item.state == "APPROVED" for item in requirements)
        else NO_DECISION
    )


EXTENSION = Extension(
    area="review",
    tools=(Tool("review.pending", "read", "List required human decisions and their state"),),
    commands=(Command("reviews", "list required human decisions", _configure, _run),),
    reasons=ReviewReason,
    issues=(6,),
)
