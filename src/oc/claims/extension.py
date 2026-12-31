"""Registration of the claims area."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from oc.claims.graph import ClaimLog
from oc.claims.reasons import ClaimsReason
from oc.claims.trace import ClaimGraph, Terms
from oc.core.canonical import MAX_DOCUMENT_BYTES, digest_object, loads
from oc.core.cli import NO_DECISION, OK, emit
from oc.core.errors import OcError, Reason
from oc.core.extensions import Command, Extension, Tool
from oc.core.paths import read_below
from oc.core.schema import validate
from oc.review.ledger import ReviewLedger
from oc.rights.policy import RightsPolicy


# `oc trace` belongs to the index area, and two areas cannot register one name.
# These two functions are public so that a shared command can offer them too.
def configure_trace(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("claim_id")
    parser.add_argument(
        "bundle", type=Path, help="directory holding graph.json, reviews.json and policy.json"
    )
    parser.add_argument("--as-of", required=True)
    parser.add_argument("--audience", default="operator")
    parser.add_argument("--claim-revision", help="trace one exact revision visible at AS-OF")
    parser.add_argument("--graph-head", help="expected digest of the final graph entry")
    parser.add_argument("--policy-revision", help="expected rights policy digest")


def _document(root: Path, name: str, *, optional: bool = False) -> Any:
    try:
        return loads(read_below(root, name, limit=MAX_DOCUMENT_BYTES))
    except OcError as error:
        if optional and error.code == Reason.SOURCE_MISSING:
            return None
        raise


def run_trace(args: argparse.Namespace) -> int:
    log = ClaimLog(_document(args.bundle, "graph.json"), expected_head=args.graph_head)
    reviews_document = _document(args.bundle, "reviews.json", optional=True)
    policy_document = _document(args.bundle, "policy.json", optional=True)
    reviews = ReviewLedger(reviews_document) if reviews_document is not None else None
    rights = RightsPolicy(policy_document, reviews) if policy_document is not None else None
    policy_revision = args.policy_revision or (
        rights.revision if rights is not None else digest_object("claims.policy_unavailable", None)
    )
    graph = ClaimGraph(log, reviews, Terms(rights, policy_revision, args.audience))
    trace = graph.trace(args.claim_id, args.as_of, revision_digest=args.claim_revision)
    validate(trace, "v1/claims/trace.schema.json")
    emit(trace)
    return OK if trace["status"] == "ANSWERED" else NO_DECISION


EXTENSION = Extension(
    area="claims",
    tools=(Tool("claim.trace", "read", "Show a claim's evidence, reviews and disputes at a time"),),
    commands=(Command("claim", "trace a claim at a given time", configure_trace, run_trace),),
    reasons=ClaimsReason,
    issues=(7,),
)
