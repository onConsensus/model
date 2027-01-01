"""Check that a release candidate is complete, and freeze it.

A check counts only if it completed with `success` on the exact revision that is
to be frozen. A check that is missing, skipped, neutral or still running did not
pass. An area with a known open defect, or one that only its author has looked
at, is not ready either.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import SCHEMA_VERSION, parse_time
from oc.core.errors import OcError
from oc.evaluation.scorer import scorer_identity
from oc.evaluation.suite import PUBLIC_SPLIT, Suite
from oc.evaluation.suite import load_document as load_evaluation_document
from oc.qualification.documents import check_seal, load_document, plan_digest, seal, suite_plan
from oc.qualification.reasons import QualificationReason as R

CUSTODY = "suite_custody"
RUN = "qualification_run"
RESULT = "qualification_result"
OWNER = "supervised_use"
# The planned issues a release has to cover: all but the master issue, this
# qualification (#30) and the gap assessment that follows it (#31).
PLANNED_ISSUES = frozenset(range(2, 30))


def _state(runs: Sequence[Mapping[str, Any]]) -> R | None:
    if not runs or any(run["status"] != "completed" for run in runs):
        return R.QUALIFICATION_CHECK_MISSING
    if any(run["conclusion"] in ("failure", "timed_out", "startup_failure") for run in runs):
        return R.QUALIFICATION_CHECK_FAILED
    passed = all(run["conclusion"] == "success" for run in runs)
    return None if passed else R.QUALIFICATION_CHECK_MISSING


def readiness(release: Any) -> dict[str, Any]:
    """What each area still lacks. An area that published nothing is not ready."""
    load_document(release, "release")
    names = [area["area"] for area in release["areas"]]
    if len(set(names)) != len(names):
        raise OcError(R.QUALIFICATION_DOCUMENT_INVALID, "an area is listed twice")
    areas = []
    for area in sorted(release["areas"], key=lambda item: str(item["area"])):
        codes: set[str] = set()
        checks = []
        for name in area["required_checks"]:
            runs = [
                run for run in release["check_runs"]
                if run["revision"] == area["revision"] and run["name"] == name
            ]  # fmt: skip
            if problem := _state(runs):
                codes.add(problem.value)
                checks.append(name)
        interfaces = sorted(set(area["required_interfaces"]) - set(area["published_interfaces"]))
        if interfaces:
            codes.add(R.QUALIFICATION_INTERFACE_MISSING.value)
        if area["open_defects"] is None:
            codes.add(R.QUALIFICATION_NOT_REVIEWED.value)
        elif area["open_defects"]:
            codes.add(R.QUALIFICATION_DEFECT_OPEN.value)
        if area["revision"] is None:
            codes.add(R.QUALIFICATION_NOT_PUBLISHED.value)
        areas.append(
            {
                "area": area["area"],
                "outcome": "NOT_READY" if codes else "READY",
                "reason_codes": sorted(codes),
                "missing_checks": checks,
                "missing_interfaces": interfaces,
                "implemented": "RECORDED" if area["revision"] else "NOT_DOCUMENTED",
                "tested": "RECORDED" if area["revision"] and not checks else "PENDING",
                "independently_evaluated": "PENDING",
                "human_approved": "PENDING",
            }
        )
    covered = {issue for area in release["areas"] for issue in area["issues"]}
    uncovered = sorted(PLANNED_ISSUES - covered)
    ready = not uncovered and all(area["outcome"] == "READY" for area in areas)
    return seal(
        "readiness",
        {
            "schema_version": SCHEMA_VERSION,
            "release_digest": digest_object("qualification_release", release),
            "outcome": "READY" if ready else "NOT_READY",
            "areas": areas,
            "uncovered_issues": uncovered,
        },
    )


def freeze(
    ready: Any,
    *,
    candidate_id: str,
    frozen_on: str,
    components: Mapping[str, Any],
    sealed_suite_digest: str,
    implementers: Sequence[str],
) -> dict[str, Any]:
    """Fix the candidate. Refused while any area is not ready."""
    check_seal("readiness", ready)
    if (
        ready["outcome"] != "READY"
        or not ready["areas"]
        or len({area["area"] for area in ready["areas"]}) != len(ready["areas"])
        or ready["uncovered_issues"]
        or any(area["outcome"] != "READY" for area in ready["areas"])
    ):
        raise OcError(R.QUALIFICATION_NOT_READY, "an area is not ready to be frozen")
    parse_time(frozen_on, "/frozen_on")
    if components.get("scorer") != scorer_identity()["digest"]:
        raise OcError(R.QUALIFICATION_CANDIDATE_CHANGED, "the scorer is not the current one")
    return seal(
        "freeze",
        {
            "schema_version": SCHEMA_VERSION,
            "candidate_id": candidate_id,
            "frozen_on": frozen_on,
            "readiness_digest": ready["readiness_digest"],
            "components": dict(components),
            "sealed_suite_digest": sealed_suite_digest,
            "implementers": sorted(implementers),
        },
    )


def handoff(ready: Any, frozen: Any | None, development: Suite, criteria: Any) -> dict[str, Any]:
    """The package for an independent evaluator. Its status is always pending."""
    return handoff_manifest(ready, frozen, development.manifest, criteria)


def handoff_manifest(
    ready: Any, frozen: Any | None, manifest: Any, criteria: Any
) -> dict[str, Any]:
    """Prepare a pending handoff using the development commitment alone."""
    check_seal("readiness", ready)
    if not isinstance(manifest, dict) or manifest.get("split") != PUBLIC_SPLIT:
        raise OcError(R.QUALIFICATION_PRIVATE_INPUT, "handoff requires a public development suite")
    load_evaluation_document(manifest, "suite")
    open_items = {code for area in ready["areas"] for code in area["reason_codes"]}
    if ready["uncovered_issues"]:
        open_items.add(R.QUALIFICATION_NOT_PUBLISHED.value)
    if frozen is None:
        open_items.add(R.QUALIFICATION_NO_FREEZE.value)
    else:
        check_seal("freeze", frozen)
        if frozen["readiness_digest"] != ready["readiness_digest"]:
            raise OcError(R.QUALIFICATION_CANDIDATE_CHANGED, "the freeze is of another release")
        if frozen["components"]["criteria"] != digest_object("evaluation_criteria", criteria):
            raise OcError(R.QUALIFICATION_CANDIDATE_CHANGED, "the freeze uses other criteria")
    # Whoever builds this package cannot know of these decisions, so they stay open.
    open_items |= {
        R.QUALIFICATION_CUSTODY_MISSING.value,
        R.QUALIFICATION_RUN_NOT_AUTHORIZED.value,
        R.QUALIFICATION_EVALUATOR_MISSING.value,
        R.QUALIFICATION_LEAK_CHECK_MISSING.value,
        R.QUALIFICATION_RUN_RECEIPT_MISSING.value,
    }
    if frozen is None or "protocol" not in frozen["components"]:
        open_items.add(R.QUALIFICATION_PROTOCOL_MISSING.value)
    subject = frozen["freeze_digest"] if frozen else None
    return seal(
        "handoff",
        {
            "schema_version": SCHEMA_VERSION,
            "status": "PENDING_INDEPENDENT_QUALIFICATION",
            "readiness_digest": ready["readiness_digest"],
            "freeze_digest": subject,
            "plan_digest": plan_digest(suite_plan()),
            "criteria_digest": digest_object("evaluation_criteria", criteria),
            "scorer": scorer_identity(),
            "development_suite_digest": digest_object("evaluation_suite", manifest),
            "open_items": sorted(open_items),
            "readiness_matrix": ready["areas"],
            "evidence_required": [
                "frozen_protocol",
                "evaluator_environment_and_expiry",
                "difficulty_profile_and_case_set_commitments",
                "paired_outcomes_and_observed_resource_maxima",
                "sealed_custody_and_reserve",
                "clean_lineage_inventories",
                "matched_route_receipts",
                "private_failure_archive",
                "aggregate_scores",
            ],
            "limitations": [
                R.QUALIFICATION_PROSE_NOT_SCORED.value,
                R.QUALIFICATION_ZERO_IS_NOT_NO_RISK.value,
            ],
            "decisions_needed": [
                {"decision_type": CUSTODY, "by": "custodian", "subject_digest": None},
                {"decision_type": RUN, "by": "release_owner", "subject_digest": subject},
                {"decision_type": RESULT, "by": "evaluator", "subject_digest": None},
                {"decision_type": OWNER, "by": "release_owner", "subject_digest": None},
            ],
        },
    )
