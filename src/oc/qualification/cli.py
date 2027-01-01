"""`oc qualification`: release readiness and the handoff to an evaluator."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from oc.core.canonical import load_file, loads
from oc.core.cli import NO_DECISION, OK, emit
from oc.core.errors import OcError
from oc.core.extensions import Command
from oc.core.interfaces import HumanDecision
from oc.core.paths import read_below
from oc.evaluation.criteria import load_criteria
from oc.qualification.gate import Evidence, review_candidate
from oc.qualification.lifecycle import reassessment
from oc.qualification.reasons import QualificationReason as R
from oc.qualification.release import freeze, handoff_manifest, readiness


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
    package.add_argument("--criteria", type=Path)
    candidate = actions.add_parser("freeze", help="freeze an exact candidate from readiness inputs")
    candidate.add_argument("release", type=Path)
    candidate.add_argument("--components", type=Path, required=True)
    candidate.add_argument("--candidate-id", required=True)
    candidate.add_argument("--frozen-on", required=True)
    candidate.add_argument("--sealed-suite-digest", required=True)
    candidate.add_argument("--implementer", action="append", required=True)
    review = actions.add_parser("review", help="review a frozen candidate")
    review.add_argument("freeze", type=Path)
    review.add_argument("--as-of", required=True)
    review.add_argument("--current-components", type=Path, help="component digests as they are now")
    review.add_argument("--criteria", type=Path)
    for name in (
        "custody", "contamination", "report", "baseline", "protocol", "run",
        "release", "profile", "evaluator-spec",
    ):  # fmt: skip
        review.add_argument(f"--{name}", type=Path)
    assess = actions.add_parser("reassess", help="plan regression qualification after a change")
    assess.add_argument("freeze", type=Path)
    assess.add_argument("--as-of", required=True)
    for name in ("current-components", "protocol", "evaluator-spec", "previous-run"):
        assess.add_argument(f"--{name}", type=Path)


def _optional(path: Path | None) -> Any:
    return load_file(path) if path else None


def _run(args: argparse.Namespace) -> int:
    if args.action == "readiness":
        found = readiness(load_file(args.release))
        emit(found)
        return OK if found["outcome"] == "READY" else NO_DECISION
    if args.action == "freeze":
        emit(freeze(
            readiness(load_file(args.release)), candidate_id=args.candidate_id,
            frozen_on=args.frozen_on, components=load_file(args.components),
            sealed_suite_digest=args.sealed_suite_digest, implementers=args.implementer,
        ))  # fmt: skip
        return OK
    if args.action == "reassess":
        try:
            emit(reassessment(
                load_file(args.freeze), _optional(args.current_components), args.as_of,
                protocol=_optional(args.protocol), spec=_optional(args.evaluator_spec),
                previous_run=_optional(args.previous_run),
            ))  # fmt: skip
        except OcError:
            raise OcError(
                R.QUALIFICATION_DOCUMENT_INVALID, "invalid qualification evidence"
            ) from None
        return NO_DECISION
    criteria = load_file(args.criteria) if args.criteria else load_criteria("qualification")
    if args.action == "handoff":
        frozen = load_file(args.freeze) if args.freeze else None
        found = readiness(load_file(args.release))
        try:
            manifest = loads(read_below(args.suite, "suite.json"))
        except OcError:
            raise OcError(
                R.QUALIFICATION_PRIVATE_INPUT, "development manifest unavailable"
            ) from None
        emit(handoff_manifest(found, frozen, manifest, criteria))
        return NO_DECISION  # it is always pending
    try:
        frozen = load_file(args.freeze)
        parts = {
            name: load_file(path)
            for name in (
                "current_components",
                "custody",
                "contamination",
                "report",
                "baseline",
                "protocol",
                "run",
                "release",
                "profile",
                "evaluator_spec",
            )
            if (path := getattr(args, name)) is not None
        }
        evidence = Evidence(criteria, **parts)
        emit(review_candidate(frozen, evidence, NoReviews(), args.as_of))
    except OcError:
        raise OcError(R.QUALIFICATION_DOCUMENT_INVALID, "invalid qualification evidence") from None
    return NO_DECISION  # without a review registry no review can end


COMMANDS = (Command("qualification", "prepare an independent qualification", _configure, _run),)
