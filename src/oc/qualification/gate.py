"""Decide what an independent qualification run allows.

The best possible outcome is a proposal to the owner. Nothing here can qualify a
candidate, and nothing that its builders produce alone can reach the proposal:
custody, the run and the result each need a recorded decision by a person, and
the custodian and evaluator must not be implementers.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import SCHEMA_VERSION, parse_time
from oc.core.interfaces import HumanDecision, ReviewRegistry
from oc.evaluation.criteria import assess, weaker
from oc.evaluation.suite import check_sealed
from oc.evaluation.taxonomy import FAMILIES
from oc.qualification.documents import check_seal, plan_digest, seal, suite_plan
from oc.qualification.reasons import QualificationReason as R
from oc.qualification.release import CUSTODY, RESULT, RUN

METRICS = (
    "correct", "answerable_correct", "justified_refusal", "unsupported_refusal",
    "false_assurance", "citation_correct", "unsupported_assertion", "evidence_completeness",
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class Evidence:
    """Everything a review can rest on. A missing part leaves it pending."""

    criteria: Any
    current_components: Mapping[str, Any] | None = None  # read again at review time
    custody: Any | None = None
    contamination: Any | None = None
    report: Any | None = None  # aggregate form only
    baseline: Any | None = None


@dataclass(slots=True)
class _Review:
    frozen: Mapping[str, Any]
    reviews: ReviewRegistry
    as_of: str
    checks: list[dict[str, Any]] = field(default_factory=list)

    def add(self, check: str, holds: bool | None, code: R, scope: str = "overall") -> None:
        """`holds` is None if the evidence is missing."""
        outcome = "UNKNOWN" if holds is None else "PASS" if holds else "FAIL"
        self.checks.append(
            {
                "check": check,
                "scope": scope,
                "outcome": outcome,
                "reason_codes": [] if holds else [code.value],
            }
        )

    def decisions(self, kind: str, subject: str) -> list[HumanDecision]:
        now = parse_time(self.as_of)
        return [
            item for item in self.reviews.decisions(subject, self.as_of)
            if item.decision_type == kind
            and item.subject_digest == subject
            and parse_time(item.decided_at) <= now
            and (item.expires is None or parse_time(item.expires) > now)
        ]  # fmt: skip

    def signed(self, check: str, kind: str, subject: str, person: str, missing: R) -> None:
        """A decision by this person, who did not build the candidate."""
        if person in self.frozen["implementers"]:
            self.add(check, False, R.QUALIFICATION_SELF_EVALUATION)
            return
        people = {item.identity_ref for item in self.decisions(kind, subject)}
        if person not in people and people & set(self.frozen["implementers"]):
            self.add(check, False, R.QUALIFICATION_SELF_EVALUATION)
        else:
            self.add(check, True if person in people else None, missing)


def _composition(custody: Mapping[str, Any]) -> bool:
    plan = suite_plan()
    if custody["plan_digest"] != plan_digest(plan):
        return False
    for family, wanted in plan["families"].items():
        held = custody["composition"].get(family, {"cases": 0, "refusals": 0})
        if held["cases"] < wanted["cases"] or held["refusals"] < wanted["refusals"]:
            return False
    return True


def _check_custody(review: _Review, evidence: Evidence) -> None:
    custody, sealed_suite = evidence.custody, review.frozen["sealed_suite_digest"]
    if custody is None:
        review.add("custody", None, R.QUALIFICATION_CUSTODY_MISSING)
        return
    check_seal("custody", custody)
    review.signed(
        "custody", CUSTODY, custody["custody_digest"], custody["custodian_ref"],
        R.QUALIFICATION_CUSTODY_MISSING,
    )  # fmt: skip
    review.add(
        "suite.unchanged", custody["suite_digest"] == sealed_suite, R.QUALIFICATION_SUITE_CHANGED
    )
    review.add(
        "suite.unused", sealed_suite not in custody["used_suite_digests"],
        R.QUALIFICATION_SUITE_SPENT,
    )  # fmt: skip
    review.add("suite.composition", _composition(custody), R.QUALIFICATION_COMPOSITION)
    fresh = custody["reserve_digest"] not in (sealed_suite, *custody["used_suite_digests"])
    enough = custody["reserve_cases_per_family"] >= suite_plan()["reserve_cases_per_family"]
    review.add("reserve", fresh and enough, R.QUALIFICATION_RESERVE_MISSING)


def _check_leaks(review: _Review, evidence: Evidence) -> None:
    found, custody = evidence.contamination, evidence.custody
    if found is None or custody is None:
        review.add("leakage", None, R.QUALIFICATION_LEAK_CHECK_MISSING)
        return
    check_sealed("contamination", found)
    if found["outcome"] == "CONTAMINATED":
        review.add("leakage", False, R.QUALIFICATION_CONTAMINATED)
        return
    # Clean means nothing if a side of the comparison was left out.
    sizes = found["splits"]
    held = sum(item["cases"] for item in custody["composition"].values())
    reserve = custody["reserve_cases_per_family"] * len(FAMILIES)
    compared = (
        found["contamination_digest"] == custody["contamination_digest"]
        and sizes.get("development", 0) > 0
        and sizes.get("retrieval", 0) > 0
        and sizes.get("qualification", 0) == held
        and sizes.get("reserve", 0) >= reserve
        and (review.frozen["components"]["model"] is None or sizes.get("training", 0) > 0)
    )
    review.add("leakage", True if compared else None, R.QUALIFICATION_LEAK_CHECK_MISSING)


def _check_report(review: _Review, evidence: Evidence) -> str | None:
    """Checks on the run itself. Returns the outcome of the criteria."""
    report, custody, frozen = evidence.report, evidence.custody, review.frozen
    if report is None or custody is None:
        review.add("result", None, R.QUALIFICATION_EVALUATOR_MISSING)
        return None
    check_sealed("report", report)
    review.signed(
        "result", RESULT, report["report_digest"], custody["evaluator_ref"],
        R.QUALIFICATION_EVALUATOR_MISSING,
    )  # fmt: skip
    review.add(
        "report.candidate",
        report["system_digest"] == frozen["components"]["system"]
        and report["scorer"]["digest"] == frozen["components"]["scorer"],
        R.QUALIFICATION_CANDIDATE_CHANGED,
    )
    review.add(
        "report.suite",
        report["suite_digest"] == frozen["sealed_suite_digest"]
        and report["split"] == "qualification"
        and {name: block["cases"] for name, block in report["families"].items()}
        == {name: item["cases"] for name, item in custody["composition"].items()},
        R.QUALIFICATION_SUITE_CHANGED,
    )
    review.add("report.aggregate", report["results"] is None, R.QUALIFICATION_CASES_DISCLOSED)
    review.add("report.measured", report["basis"] == "MEASURED", R.QUALIFICATION_NOT_MEASURED)

    # The same suite holds the same tasks, and with them the same budgets.
    baseline = evidence.baseline
    if baseline is None:
        review.add("baseline", None, R.QUALIFICATION_NO_BASELINE)
    else:
        check_sealed("report", baseline)
        same = all(baseline[name] == report[name] for name in ("suite_digest", "scorer"))
        fits = same and baseline["route"] == "deterministic_lookup"
        review.add(
            "baseline", fits and baseline["basis"] == "MEASURED", R.QUALIFICATION_NO_BASELINE
        )
        review.add(
            "baseline.aggregate", baseline["results"] is None, R.QUALIFICATION_CASES_DISCLOSED
        )
        gains = [
            item["overall"]["rates"]["correct"]["numerator"] for item in (report, baseline)
        ]  # fmt: skip
        review.add("baseline.gain", gains[0] > gains[1], R.QUALIFICATION_NO_GAIN)

    outcome = assess(report, evidence.criteria)
    for item in outcome["checks"]:
        review.checks.append(
            {
                "check": f"criteria.{item['check']}",
                "scope": item["scope"],
                "outcome": item["outcome"],
                "reason_codes": item["reason_codes"],
            }
        )
    return str(outcome["outcome"])


def _resources(report: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if report is None:
        return None
    block = report["overall"]
    return {
        "attempts": block["attempts"],
        "p95_ms": block["duration_ms"]["p95"],
        "tokens": block["tokens"],
        "cost_microusd": block["cost_microusd"]["total"],
        "reviewer_minutes": block["reviewer_minutes"]["total"],
    }


def _limitations(report: Mapping[str, Any] | None, criteria: Mapping[str, Any]) -> list[str]:
    codes = {R.QUALIFICATION_PROSE_NOT_SCORED.value}
    if report is not None:
        codes.add(R.QUALIFICATION_ZERO_IS_NOT_NO_RISK.value)
        blocks = report["families"].values()
        if any(b["lineage_clusters"] < b["cases"] for b in blocks):
            codes.add(R.QUALIFICATION_RELATED_CASES.value)
        if any(
            (b["rates"]["correct"]["low_ppm"] or 0) < criteria["min_correct_ppm"] for b in blocks
        ):
            codes.add(R.QUALIFICATION_WIDE_INTERVAL.value)
        if any(report["overall"][n]["missing"] for n in ("cost_microusd", "reviewer_minutes")):
            codes.add(R.QUALIFICATION_COST_UNKNOWN.value)
    return sorted(codes)


def _outcome(checks: list[dict[str, Any]], criteria: str | None) -> str:
    """Integrity first, then missing evidence, then the numbers."""
    integrity = [item for item in checks if not item["check"].startswith("criteria.")]
    blocking = ("criteria.critical_violations", "criteria.family_present")
    if any(i["outcome"] == "FAIL" for i in integrity if i["check"] != "baseline.gain") or any(
        item["outcome"] == "FAIL" for item in checks if item["check"] in blocking
    ):
        return "BLOCKED"
    if any(item["outcome"] == "UNKNOWN" for item in checks) or criteria is None:
        return "PENDING"
    passed = all(item["outcome"] == "PASS" for item in checks)
    return "PROPOSE_SUPERVISED_USE" if passed else "BELOW_CRITERIA"


def review_candidate(
    frozen: Any, evidence: Evidence, reviews: ReviewRegistry, as_of: str
) -> dict[str, Any]:
    """Review one frozen candidate. The result is a proposal at best."""
    check_seal("freeze", frozen)
    review = _Review(frozen, reviews, as_of)
    criteria_digest = digest_object("evaluation_criteria", evidence.criteria)
    unchanged: bool | None = criteria_digest == frozen["components"]["criteria"]
    if evidence.current_components is None:
        unchanged = None if unchanged else False
    elif dict(evidence.current_components) != frozen["components"]:
        unchanged = False
    review.add("candidate.unchanged", unchanged, R.QUALIFICATION_CANDIDATE_CHANGED)
    review.add("targets.programme", not weaker(evidence.criteria), R.QUALIFICATION_CRITERIA_WEAKER)
    runs = review.decisions(RUN, frozen["freeze_digest"])
    authorized = any(item.role == "release_owner" for item in runs)
    review.add("run.authorized", True if authorized else None, R.QUALIFICATION_RUN_NOT_AUTHORIZED)
    _check_custody(review, evidence)
    _check_leaks(review, evidence)
    criteria = _check_report(review, evidence)
    report = evidence.report
    return seal(
        "verdict",
        {
            "schema_version": SCHEMA_VERSION,
            "freeze_digest": frozen["freeze_digest"],
            "report_digest": report["report_digest"] if report else None,
            "baseline_report_digest": evidence.baseline["report_digest"]
            if evidence.baseline
            else None,
            "custody_digest": evidence.custody["custody_digest"] if evidence.custody else None,
            "as_of": as_of,
            "outcome": _outcome(review.checks, criteria),
            "checks": review.checks,
            "metrics": {
                scope: {name: block["rates"][name] for name in METRICS}
                for scope, block in {"overall": report["overall"], **report["families"]}.items()
            }
            if report
            else None,
            "resources": {
                "candidate": _resources(report),
                "baseline": _resources(evidence.baseline),
            },
            "limitations": _limitations(report, evidence.criteria),
            "needs_owner_decision": True,
            "grants_qualification": False,
            "grants_publication": False,
        },
    )
