"""Registration of the review area."""

from __future__ import annotations

import argparse
from pathlib import Path

from oc.core.canonical import digest_object, load_file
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
    parser.add_argument("--subject-digest", help="inspect decisions for an exact artifact digest")


def _run(args: argparse.Namespace) -> int:
    ledger = ReviewLedger(load_file(args.ledger), expected_head=args.head)
    if args.subject_digest is not None:
        active = {item.receipt_digest for item in ledger.decisions(args.subject_digest, args.as_of)}
        body = {
            "schema_version": SCHEMA_VERSION,
            "as_of": args.as_of,
            "ledger_head": ledger.head,
            "subject_digest": args.subject_digest,
            "receipts": [
                {
                    "receipt_digest": item.receipt_digest,
                    "decision_type": item.receipt["decision_type"],
                    "role": item.receipt["role"],
                    "outcome": item.receipt["outcome"],
                    "decided_at": item.receipt["decided_at"],
                    "expires": item.receipt["expires"],
                    "effective_approval": item.receipt_digest in active,
                    "blocking_objection": item.rejects,
                    "reason_codes": [code.value for code in item.codes],
                }
                for item in ledger.history(args.as_of)
                if item.receipt["subject_digest"] == args.subject_digest
            ],
        }
        report = body | {"audit_digest": digest_object("review.audit", body)}
        validate(report, "v1/review/audit.schema.json")
        emit(report)
        return NO_DECISION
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
