"""Registration of the rights area."""

from __future__ import annotations

import argparse
from pathlib import Path

from oc.core.canonical import digest_object, load_file
from oc.core.cli import DENIED, NO_DECISION, OK, emit
from oc.core.contracts import Locator, SourceRef, check_version
from oc.core.errors import OcError, Reason
from oc.core.extensions import Command, Extension, Tool
from oc.core.interfaces import Action, RightsResult
from oc.core.schema import validate
from oc.review.ledger import ReviewLedger
from oc.rights.assessment import evaluate_derived, invalidation_plan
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
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--derived", action="store_true", help="evaluate an exact artifact lineage")
    modes.add_argument("--revocations", action="store_true", help="plan invalidation from lineage")
    modes.add_argument("--at", action="append", help="add a UTC instant to a historical audit")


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
    if args.derived:
        report = evaluate_derived(policy, query)
        emit(report)
        return _EXIT[RightsResult(report["result"])]
    if args.revocations:
        emit(invalidation_plan(policy, query))
        return OK
    check_version(query)
    validate(query, "v1/rights/query.schema.json")
    span = query["span"]
    if span is not None:
        validate(span, "v1/rights/span.schema.json")
    source = SourceRef.from_dict(query["source"])
    locator = Locator.from_dict(span) if span is not None else None
    action = Action(query["action"])
    audience = query["audience"]
    revision = query.get("policy_revision", policy.revision)
    if args.at is not None:
        if len(args.at) > 100:
            raise OcError(Reason.SCHEMA_INVALID, "at most 100 additional audit instants")
        body = {
            "schema_version": "1.0",
            "policy_revision": policy.revision,
            "authorizes_live_use": False,
            "checks": [
                policy.explain(source, locator, action, audience, instant, revision).to_dict()
                for instant in sorted({query["as_of"], *args.at})
            ],
        }
        timeline = body | {"timeline_digest": digest_object("rights.timeline", body)}
        validate(timeline, "v1/rights/timeline.schema.json")
        emit(timeline)
        return NO_DECISION
    evaluation = policy.explain(source, locator, action, audience, query["as_of"], revision)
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
