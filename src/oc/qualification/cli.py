"""`oc qualification`: release readiness and the handoff to an evaluator."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path

from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, emit
from oc.core.extensions import Command
from oc.core.interfaces import HumanDecision
from oc.evaluation.criteria import load_criteria
from oc.evaluation.suite import Suite
from oc.qualification.gate import Evidence, review_candidate
from oc.qualification.release import handoff, readiness


class NoReviews:
    """Used until the review area (#6) provides a registry. No decision exists."""

    def decisions(self, subject_digest: str, as_of: str) -> Sequence[HumanDecision]:
        return ()


def _configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    ready = actions.add_parser("readiness", help="list what a release still lacks")
    ready.add_argument("release", type=Path)
    package = actions.add_parser("handoff", help="prepare the package for an evaluator")
    package.add_argument("release", type=Path)
    package.add_argument("--suite", type=Path, required=True, help="the public development suite")
    package.add_argument("--freeze", type=Path)
    review = actions.add_parser("review", help="review a frozen candidate")
    review.add_argument("freeze", type=Path)
    review.add_argument("--as-of", required=True)
    review.add_argument("--current-components", type=Path, help="component digests as they are now")
    for name in ("custody", "contamination", "report", "baseline"):
        review.add_argument(f"--{name}", type=Path)


def _run(args: argparse.Namespace) -> int:
    if args.action == "readiness":
        found = readiness(load_file(args.release))
        emit(found)
        return OK if found["outcome"] == "READY" else NO_DECISION
    criteria = load_criteria("qualification")
    if args.action == "handoff":
        frozen = load_file(args.freeze) if args.freeze else None
        found = readiness(load_file(args.release))
        emit(handoff(found, frozen, Suite.load(args.suite), criteria))
        return NO_DECISION  # it is always pending
    frozen = load_file(args.freeze)
    parts = {
        name: load_file(path)
        for name in ("current_components", "custody", "contamination", "report", "baseline")
        if (path := getattr(args, name)) is not None
    }
    evidence = Evidence(criteria, **parts)
    emit(review_candidate(frozen, evidence, NoReviews(), args.as_of))
    return NO_DECISION  # without a review registry no review can end


COMMANDS = (Command("qualification", "prepare an independent qualification", _configure, _run),)
