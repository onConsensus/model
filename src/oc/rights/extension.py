"""Registration of the rights area."""

from __future__ import annotations

import argparse
from pathlib import Path

from oc.core.canonical import load_file
from oc.core.cli import DENIED, NO_DECISION, OK, emit
from oc.core.contracts import Locator, SourceRef, check_version
from oc.core.errors import OcError, Reason
from oc.core.extensions import Command, Extension, Tool
from oc.core.interfaces import Action, RightsResult
from oc.core.schema import validate
from oc.review.ledger import ReviewLedger
from oc.rights.policy import RightsPolicy
from oc.rights.reasons import RightsReason

_EXIT = {RightsResult.ALLOW: OK, RightsResult.DENY: DENIED, RightsResult.UNKNOWN: NO_DECISION}


def _configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("policy", type=Path)
    parser.add_argument("query", type=Path)
    parser.add_argument(
        "--reviews", type=Path, help="review ledger; without one, nothing is confirmed"
    )
    parser.add_argument("--review-head", help="expected digest of the final review entry")


def _run(args: argparse.Namespace) -> int:
    if args.review_head and args.reviews is None:
        raise OcError(Reason.SCHEMA_INVALID, "--review-head requires --reviews")
    reviews = (
        ReviewLedger(load_file(args.reviews), expected_head=args.review_head)
        if args.reviews
        else None
    )
    policy = RightsPolicy.load(args.policy, reviews)
    query = load_file(args.query)
    check_version(query)
    validate(query, "v1/rights/query.schema.json")
    span = query["span"]
    if span is not None:
        validate(span, "v1/rights/span.schema.json")
    evaluation = policy.explain(
        SourceRef.from_dict(query["source"]),
        Locator.from_dict(span) if span is not None else None,
        Action(query["action"]),
        query["audience"],
        query["as_of"],
        query.get("policy_revision", policy.revision),
    )
    result = evaluation.to_dict()
    validate(result, "v1/rights/evaluation.schema.json")
    emit(result)
    return _EXIT[evaluation.result]


EXTENSION = Extension(
    area="rights",
    tools=(Tool("rights.evaluate", "read", "Decide whether one exact use is permitted"),),
    commands=(Command("rights", "decide whether one use is permitted", _configure, _run),),
    reasons=RightsReason,
    issues=(5,),
)
