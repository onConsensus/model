"""Registration of the claims area."""

from __future__ import annotations

import argparse
from pathlib import Path

from oc.claims.graph import ClaimLog
from oc.claims.reasons import ClaimsReason
from oc.claims.trace import ClaimGraph, Terms
from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, emit
from oc.core.extensions import Command, Extension, Tool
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


def run_trace(args: argparse.Namespace) -> int:
    reviews = ReviewLedger(load_file(args.bundle / "reviews.json"))
    rights = RightsPolicy.load(args.bundle / "policy.json", reviews)
    graph = ClaimGraph(
        ClaimLog(load_file(args.bundle / "graph.json")),
        reviews,
        Terms(rights, rights.revision, args.audience),
    )
    trace = graph.trace(args.claim_id, args.as_of)
    emit(trace)
    return OK if trace["status"] == "ANSWERED" else NO_DECISION


EXTENSION = Extension(
    area="claims",
    tools=(Tool("claim.trace", "read", "Show a claim's evidence, reviews and disputes at a time"),),
    commands=(Command("claim", "trace a claim at a given time", configure_trace, run_trace),),
    reasons=ClaimsReason,
    issues=(7,),
)
