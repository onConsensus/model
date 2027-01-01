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
from oc.core.errors import OcError
from oc.core.interfaces import HumanDecision, ReviewRegistry
from oc.evaluation.criteria import assess, weaker
from oc.evaluation.lineage import NEAR_DUPLICATE_PPM
from oc.evaluation.reasons import EvaluationReason
from oc.evaluation.scorer import scorer_identity
from oc.evaluation.suite import check_sealed
from oc.evaluation.taxonomy import FAMILIES
from oc.qualification.assurance import CRITICAL, coherent_report, rate_matches
from oc.qualification.comparison import (
    comparable_denominators,
    consistent_resources,
    observation_matches,
    paired_comparison,
)
from oc.qualification.documents import check_seal, plan_digest, seal, suite_plan
from oc.qualification.lifecycle import expiry
from oc.qualification.profile import matches_profile
from oc.qualification.reasons import QualificationReason as R
from oc.qualification.release import CUSTODY, RESULT, RUN, readiness

METRICS = (
    "correct", "answerable_correct", "justified_refusal", "unsupported_refusal",
    "false_assurance", "citation_correct", "unsupported_assertion", "evidence_completeness",
    "citation_fabricated", "assumption_preservation", "source_fidelity",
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
    protocol: Any | None = None
    run: Any | None = None
    release: Any | None = None
    evaluator_spec: Any | None = None
    profile: Any | None = None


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

    def decisions(self, kind: str, subject: str, at: str | None = None) -> list[HumanDecision]:
        as_of = self.as_of if at is None else at
        now = parse_time(as_of)
        return [
            item for item in self.reviews.decisions(subject, as_of)
            if item.decision_type == kind
            and item.subject_digest == subject
            and parse_time(item.decided_at) <= now
            and (item.expires is None or parse_time(item.expires) > now)
        ]  # fmt: skip

    def signed(
        self, check: str, kind: str, subject: str, person: str, missing: R, *,
        at: str | None = None, after: str | None = None,
    ) -> None:  # fmt: skip
        """A decision by this person, who did not build the candidate."""
        if person in self.frozen["implementers"]:
            self.add(check, False, R.QUALIFICATION_SELF_EVALUATION)
            return
        current = {item.receipt_digest for item in self.decisions(kind, subject)}
        people = {
            item.identity_ref for item in self.decisions(kind, subject, at)
            if item.role == "verifier"
            and item.receipt_digest in current
            and (after is None or parse_time(item.decided_at) >= parse_time(after))
        }  # fmt: skip
        if person not in people and people & set(self.frozen["implementers"]):
            self.add(check, False, R.QUALIFICATION_SELF_EVALUATION)
        else:
            self.add(check, True if person in people else None, missing)


def _composition(custody: Mapping[str, Any]) -> bool:
    plan = suite_plan()
    if (
        custody["plan_digest"] != plan_digest(plan)
        or custody["composition"].keys() != FAMILIES.keys()
    ):
        return False
    for family, wanted in plan["families"].items():
        held = custody["composition"].get(family, {"cases": 0, "refusals": 0})
        if (
            held["cases"] < wanted["cases"]
            or not wanted["refusals"] <= held["refusals"] <= held["cases"]
        ):
            return False
    return True


def _task_mix(custody: Mapping[str, Any]) -> bool | None:
    composition = custody["composition"]
    plan = suite_plan()["families"]
    if not all("task_types" in composition.get(family, {}) for family in FAMILIES):
        return None
    expected_types = {task for family in plan.values() for task in family["task_types"]}
    for family in FAMILIES:
        counts = composition[family]["task_types"]
        if (
            counts.keys() - expected_types
            or sum(counts.values()) != composition[family]["cases"]
            or any(
                counts.get(kind, 0) < count for kind, count in plan[family]["task_types"].items()
            )
        ):
            return False
    return True


def _check_custody(review: _Review, evidence: Evidence, at: str | None) -> None:
    custody, sealed_suite = evidence.custody, review.frozen["sealed_suite_digest"]
    if custody is None:
        review.add("custody", None, R.QUALIFICATION_CUSTODY_MISSING)
        return
    check_seal("custody", custody)
    if (
        custody["evaluator_ref"] in review.frozen["implementers"]
        or custody["evaluator_ref"] == custody["custodian_ref"]
    ):
        review.add("evaluator.independent", False, R.QUALIFICATION_SELF_EVALUATION)
    review.signed(
        "custody", CUSTODY, custody["custody_digest"], custody["custodian_ref"],
        R.QUALIFICATION_CUSTODY_MISSING, at=at,
    )  # fmt: skip
    review.add(
        "suite.unchanged", custody["suite_digest"] == sealed_suite, R.QUALIFICATION_SUITE_CHANGED
    )
    review.add(
        "suite.unused", sealed_suite not in custody["used_suite_digests"],
        R.QUALIFICATION_SUITE_SPENT,
    )  # fmt: skip
    mix = _task_mix(custody)
    review.add(
        "suite.composition", mix if _composition(custody) else False,
        R.QUALIFICATION_COMPOSITION,
    )  # fmt: skip
    fresh = custody["reserve_digest"] not in (sealed_suite, *custody["used_suite_digests"])
    enough = custody["reserve_cases_per_family"] >= suite_plan()["reserve_cases_per_family"]
    review.add("reserve", fresh and enough, R.QUALIFICATION_RESERVE_MISSING)


def _check_protocol(review: _Review, evidence: Evidence) -> None:
    protocol = evidence.protocol
    if protocol is None:
        review.add("protocol", None, R.QUALIFICATION_PROTOCOL_MISSING)
        return
    check_seal("protocol", protocol)
    conditions = check_seal("conditions", protocol["conditions"])
    if "protocol" not in review.frozen["components"]:
        review.add("protocol", None, R.QUALIFICATION_PROTOCOL_MISSING)
        return
    datasets = protocol["datasets"]
    frozen, custody = review.frozen, evidence.custody
    components = frozen["components"]
    fits = (
        protocol["protocol_digest"] == components["protocol"]
        and len({item["artifact_digest"] for item in datasets.values()}) == len(datasets)
        and datasets["qualification"]["artifact_digest"] == frozen["sealed_suite_digest"]
        and datasets["retrieval"]["artifact_digest"] == components["index"]
        and conditions["suite_digest"] == frozen["sealed_suite_digest"]
        and conditions["policy_revision"] == components["policy"]
        and conditions["environment_digest"] == components["environment"]
        and conditions["index_digest"] == components["index"]
        and conditions["scorer_digest"] == components["scorer"]
        and parse_time(conditions["as_of"]) <= parse_time(frozen["frozen_on"])
        and protocol["baseline_system_digest"] != components["system"]
        and (components["model"] is None or "training" in datasets)
        and (custody is None or datasets["reserve"]["artifact_digest"] == custody["reserve_digest"])
    )
    review.add("protocol", fits, R.QUALIFICATION_CANDIDATE_CHANGED)


def _check_leaks(review: _Review, evidence: Evidence) -> None:
    found, custody = evidence.contamination, evidence.custody
    if found is None or custody is None:
        review.add("leakage", None, R.QUALIFICATION_LEAK_CHECK_MISSING)
        return
    check_sealed("contamination", found)
    if found["outcome"] == "CONTAMINATED" or found["findings"]:
        review.add("leakage", False, R.QUALIFICATION_CONTAMINATED)
        return
    # Clean means nothing if a side of the comparison was left out.
    sizes = found["splits"]
    held = sum(item["cases"] for item in custody["composition"].values())
    reserve = custody["reserve_cases_per_family"] * len(FAMILIES)
    protocol = evidence.protocol
    expected = protocol["datasets"] if protocol is not None else {}
    compared = (
        found["contamination_digest"] == custody["contamination_digest"]
        and sizes.keys() == expected.keys()
        and sorted(found["lineage_digests"])
        == sorted(dataset["lineage_digest"] for dataset in expected.values())
        and len(set(found["lineage_digests"])) == len(found["lineage_digests"])
        and 0 < found["near_duplicate_ppm"] <= NEAR_DUPLICATE_PPM
        and sizes.get("development", 0) > 0
        and sizes.get("retrieval", 0) > 0
        and sizes.get("qualification", 0) == held
        and sizes.get("reserve", 0) >= reserve
        and ("training" not in expected or sizes.get("training", 0) > 0)
    )
    review.add("leakage", True if compared else None, R.QUALIFICATION_LEAK_CHECK_MISSING)


def _check_report(review: _Review, evidence: Evidence) -> str | None:
    """Checks on the run itself. Returns the outcome of the criteria."""
    report, custody, frozen = evidence.report, evidence.custody, review.frozen
    if report is None or custody is None:
        review.add("result", None, R.QUALIFICATION_EVALUATOR_MISSING)
        return None
    check_sealed("report", report)
    review.add(
        "report.candidate",
        report["system_digest"] == frozen["components"]["system"]
        and report["scorer"]["digest"] == frozen["components"]["scorer"]
        and report["route"] in ("grounded", "model_only"),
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
    if not report["overall"]["outcomes"].get("UNSCORABLE", 0):
        review.add(
            "report.refusals",
            {name: block["refusable"] for name, block in report["families"].items()}
            == {name: item["refusals"] for name, item in custody["composition"].items()},
            R.QUALIFICATION_SUITE_CHANGED,
        )
    review.add("report.aggregate", report["results"] is None, R.QUALIFICATION_CASES_DISCLOSED)
    review.add("report.measured", report["basis"] == "MEASURED", R.QUALIFICATION_NOT_MEASURED)
    consistent = _check_summary(review, report, "report")

    # The same suite holds the same tasks, and with them the same budgets.
    baseline = evidence.baseline
    if baseline is None:
        review.add("baseline", None, R.QUALIFICATION_NO_BASELINE)
    else:
        check_sealed("report", baseline)
        same = all(baseline[name] == report[name] for name in ("suite_digest", "split", "scorer"))
        matched = evidence.protocol is None or (
            baseline["system_digest"] == evidence.protocol["baseline_system_digest"]
        )
        fits = same and matched and baseline["route"] == "deterministic_lookup"
        review.add(
            "baseline", fits and baseline["basis"] == "MEASURED", R.QUALIFICATION_NO_BASELINE
        )
        review.add(
            "baseline.aggregate", baseline["results"] is None, R.QUALIFICATION_CASES_DISCLOSED
        )
        if _check_summary(review, baseline, "baseline") and consistent:
            equivalent = (
                all(
                    baseline["families"].get(family, {}).get(field) == block[field]
                    for family, block in report["families"].items()
                    for field in ("cases", "lineage_clusters", "answerable", "refusable")
                )
                and baseline["families"].keys() == report["families"].keys()
            )
            incomplete = any(
                item["overall"]["outcomes"][kind]
                for item in (report, baseline)
                for kind in ("FAILED", "UNSCORABLE")
            )
            review.add("baseline.coverage", equivalent, R.QUALIFICATION_NO_BASELINE)
            if equivalent and not incomplete:
                review.add("baseline.denominators", comparable_denominators(report, baseline),
                           R.QUALIFICATION_COMPARISON_MISMATCH)  # fmt: skip
            gains = [
                item["overall"]["rates"]["correct"]["numerator"] for item in (report, baseline)
            ]  # fmt: skip
            review.add("baseline.gain", gains[0] > gains[1], R.QUALIFICATION_NO_GAIN)

    if not consistent:
        for family in sorted(FAMILIES.keys() - report["families"].keys()):
            review.checks.append({
                "check": "criteria.family_present", "scope": family, "outcome": "FAIL",
                "reason_codes": [EvaluationReason.EVALUATION_FAMILY_MISSING.value],
            })  # fmt: skip
        return None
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


def _consistent(report: Mapping[str, Any]) -> bool:
    return coherent_report(report) and consistent_resources(report)


def _check_summary(review: _Review, report: Mapping[str, Any], scope: str) -> bool:
    consistent = _consistent(report)
    review.add(f"{scope}.summary", consistent, R.QUALIFICATION_REPORT_INCONSISTENT)
    overall = report["overall"]
    incomplete = any(overall["outcomes"].get(name, 0) for name in ("FAILED", "UNSCORABLE"))
    review.add(f"{scope}.complete", None if incomplete else True, R.QUALIFICATION_INCOMPLETE_RUN)
    safe = all(
        not block["critical_violations"] and not any(
            block["violations"].get(code, 0) for code in CRITICAL
        )
        for block in (overall, *report["families"].values())
    )  # fmt: skip
    review.add(f"{scope}.safe", safe, R.QUALIFICATION_CRITICAL_VIOLATION)
    return consistent


def _check_run(review: _Review, evidence: Evidence) -> None:
    ran = evidence.run
    if ran is None:
        review.add("run.receipt", None, R.QUALIFICATION_RUN_RECEIPT_MISSING)
        return
    report, baseline = evidence.report, evidence.baseline
    custody, protocol = evidence.custody, evidence.protocol
    contamination = evidence.contamination
    if (
        report is None
        or baseline is None
        or custody is None
        or protocol is None
        or contamination is None
    ):
        return
    bound = (
        ran["freeze_digest"] == review.frozen["freeze_digest"]
        and ran["custody_digest"] == custody["custody_digest"]
        and ran["contamination_digest"] == contamination["contamination_digest"]
        and ran["candidate_report_digest"] == report["report_digest"]
        and ran["baseline_report_digest"] == baseline["report_digest"]
        and ran["candidate_conditions_digest"]
        == ran["baseline_conditions_digest"]
        == protocol["conditions"]["conditions_digest"]
        and parse_time(review.frozen["frozen_on"])
        <= parse_time(ran["started_at"])
        <= parse_time(ran["finished_at"])
        <= parse_time(review.as_of)
    )
    review.add("run.receipt", bound, R.QUALIFICATION_RUN_MISMATCH)
    complete = all(
        ran[f"{lane}_cases_attempted"] == item["overall"]["cases"] <= item["overall"]["attempts"]
        for lane, item in (("candidate", report), ("baseline", baseline))
    )
    review.add("run.coverage", complete, R.QUALIFICATION_INCOMPLETE_RUN)
    if any(
        item["overall"]["cases"] != item["overall"]["rates"].get("correct", {}).get("numerator")
        for item in (report, baseline)
    ):
        review.add(
            "run.failure_archive", True if ran["failure_archive_digest"] else None,
            R.QUALIFICATION_FAILURE_ARCHIVE_MISSING,
        )  # fmt: skip
    if corrections := ran.get("reviewer_corrections"):
        review.add(
            "run.reviewer_corrections", rate_matches(corrections["rate"]),
            R.QUALIFICATION_REPORT_INCONSISTENT,
        )  # fmt: skip
    review.signed(
        "result", RESULT, ran["run_digest"], custody["evaluator_ref"],
        R.QUALIFICATION_EVALUATOR_MISSING, after=ran["finished_at"],
    )  # fmt: skip


def _passes(review: _Review, *names: str) -> bool:
    passed = {item["check"] for item in review.checks if item["outcome"] == "PASS"}
    return all(name in passed for name in names)


def _check_execution_scope(review: _Review, evidence: Evidence, at: str | None) -> None:
    protocol = evidence.protocol
    if protocol is None:
        return
    frozen, spec = review.frozen, evidence.evaluator_spec
    if (
        spec is None
        or evidence.release is None
        or evidence.profile is None
        or "source_snapshot" not in frozen["components"]
        or "evaluator_spec_digest" not in protocol
    ):
        review.add("scope.evidence", None, R.QUALIFICATION_EXECUTION_EVIDENCE_MISSING)
        return
    check_seal("evaluator_spec", spec)
    ready = readiness(evidence.release)
    review.add("scope.release", ready["outcome"] == "READY"
               and ready["readiness_digest"] == frozen["readiness_digest"],
               R.QUALIFICATION_NOT_READY)  # fmt: skip
    times = (frozen["frozen_on"], at or review.as_of, review.as_of)
    review.add(
        "scope.clock",
        parse_time(times[0]) <= parse_time(times[1]) <= parse_time(times[2]),
        R.QUALIFICATION_RUN_MISMATCH,
    )
    review.add(
        "scope.expiry",
        not expiry(
            spec, review.as_of, finished_at=evidence.run["finished_at"] if evidence.run else None
        ),
        R.QUALIFICATION_EXPIRED,
    )
    review.add(
        "scope.environment",
        protocol["evaluator_spec_digest"] == spec["evaluator_spec_digest"]
        and frozen["components"]["environment"] == spec["environment_image"]
        and frozen["components"]["source_snapshot"]
        == protocol["conditions"]["source_snapshot_digest"],
        R.QUALIFICATION_ENVIRONMENT_MISMATCH,
    )
    custody, audit = evidence.custody, evidence.contamination
    if (
        custody is not None
        and audit is not None
        and _passes(review, "suite.composition", "reserve", "leakage")
    ):
        profile = check_seal("profile", evidence.profile)
        review.add(
            "scope.coverage",
            matches_profile(profile, custody, protocol, audit),
            R.QUALIFICATION_COVERAGE_INVALID,
        )


def _check_observations(review: _Review, evidence: Evidence) -> dict[str, Any]:
    ran, spec, profile = evidence.run, evidence.evaluator_spec, evidence.profile
    protocol, report, baseline = evidence.protocol, evidence.report, evidence.baseline
    if (
        ran is None
        or spec is None
        or profile is None
        or protocol is None
        or report is None
        or baseline is None
        or not _passes(review, "run.receipt", "scope.environment", "scope.coverage")
    ):
        return {}
    if "observations" not in ran:
        review.add("run.observations", None, R.QUALIFICATION_EXECUTION_EVIDENCE_MISSING)
        return {}
    conditions = protocol["conditions"]
    observed = ran["observations"]
    for lane, lane_report, model in (
        ("candidate", report, review.frozen["components"]["model"]),
        ("baseline", baseline, None),
    ):
        review.add(
            f"run.{lane}.limits",
            observation_matches(observed[lane], lane_report, conditions=conditions, profile=profile,
                                spec_digest=spec["evaluator_spec_digest"], model_digest=model),
            R.QUALIFICATION_RUN_OBSERVATION_MISMATCH,
        )  # fmt: skip
    if not _passes(review, "report.summary", "baseline.summary", "baseline.coverage"):
        return {}
    comparison = paired_comparison(report, baseline, observed["paired"])
    review.add("run.paired", comparison is not None, R.QUALIFICATION_COMPARISON_MISMATCH)
    return comparison or {}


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


def _preconditions(review: _Review, evidence: Evidence, at: str | None = None) -> None:
    frozen, custody = review.frozen, evidence.custody
    criteria_digest = digest_object("evaluation_criteria", evidence.criteria)
    unchanged: bool | None = (
        criteria_digest == frozen["components"]["criteria"]
        and frozen["components"]["scorer"] == scorer_identity()["digest"]
    )
    if evidence.current_components is None:
        unchanged = None if unchanged else False
    elif dict(evidence.current_components) != frozen["components"]:
        unchanged = False
    review.add("candidate.unchanged", unchanged, R.QUALIFICATION_CANDIDATE_CHANGED)
    review.add("targets.programme", not weaker(evidence.criteria), R.QUALIFICATION_CRITERIA_WEAKER)
    _check_protocol(review, evidence)
    _check_custody(review, evidence, at)
    _check_leaks(review, evidence)
    _check_execution_scope(review, evidence, at)
    runs = review.decisions(RUN, frozen["freeze_digest"], at)
    independent = {custody["evaluator_ref"], custody["custodian_ref"]} if custody else set()
    current = {item.receipt_digest for item in review.decisions(RUN, frozen["freeze_digest"])}
    authorized = any(
        item.role == "release_owner"
        and item.identity_ref not in independent
        and item.receipt_digest in current
        and parse_time(item.decided_at) >= parse_time(frozen["frozen_on"])
        for item in runs
    )
    review.add("run.authorized", True if authorized else None, R.QUALIFICATION_RUN_NOT_AUTHORIZED)


def require_run_authorization(
    frozen: Any,
    evidence: Evidence,
    reviews: ReviewRegistry,
    as_of: str,
) -> None:
    """Evaluator-side preflight for one frozen candidate, without opening any cases."""
    check_seal("freeze", frozen)
    review = _Review(frozen, reviews, as_of)
    _preconditions(review, evidence)
    if any(item["outcome"] != "PASS" for item in review.checks):
        raise OcError(R.QUALIFICATION_RUN_NOT_AUTHORIZED, "qualification preflight is incomplete")


def telemetry_metrics(report: Mapping[str, Any]) -> dict[str, Any]:
    return {
        scope: {name: block["rates"][name] for name in METRICS}
        for scope, block in {"overall": report["overall"], **report["families"]}.items()
    }


def review_candidate(
    frozen: Any, evidence: Evidence, reviews: ReviewRegistry, as_of: str
) -> dict[str, Any]:
    """Review one frozen candidate. The result is a proposal at best."""
    check_seal("freeze", frozen)
    if evidence.run is not None:
        check_seal("run", evidence.run)
    for report in (evidence.report, evidence.baseline):
        if report is not None:
            check_sealed("report", report)
    review = _Review(frozen, reviews, as_of)
    _preconditions(review, evidence, evidence.run["started_at"] if evidence.run else None)
    criteria = _check_report(review, evidence)
    _check_run(review, evidence)
    paired = _check_observations(review, evidence)
    report = evidence.report
    candidate_summary = report if report and _passes(review, "report.summary") else None
    baseline_summary = evidence.baseline if _passes(review, "baseline.summary") else None
    outcome = _outcome(review.checks, criteria)
    corrections = evidence.run.get("reviewer_corrections") if evidence.run else None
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
            "outcome": outcome,
            "paired_comparison": paired
            if _passes(
                review,
                "result",
                "run.paired",
                "scope.coverage",
                "run.candidate.limits",
                "run.baseline.limits",
                "baseline.denominators",
            )
            else {},
            "capabilities": _capabilities(review, evidence, candidate_summary, outcome),
            "checks": review.checks,
            "metrics": telemetry_metrics(candidate_summary) if candidate_summary else None,
            "baseline_metrics": telemetry_metrics(baseline_summary) if baseline_summary else None,
            "reviewer_corrections": corrections
            if corrections and rate_matches(corrections["rate"])
            else None,
            "run_digest": evidence.run["run_digest"] if evidence.run else None,
            "resources": {
                "candidate": _resources(candidate_summary),
                "baseline": _resources(baseline_summary),
            },
            "limitations": _limitations(candidate_summary, evidence.criteria),
            "needs_owner_decision": True,
            "grants_qualification": False,
            "grants_publication": False,
        },
    )


def _capabilities(
    review: _Review,
    evidence: Evidence,
    report: Mapping[str, Any] | None,
    outcome: str,
) -> dict[str, Any]:
    floor = evidence.criteria["min_correct_ppm"]
    evaluated = outcome in ("PROPOSE_SUPERVISED_USE", "BELOW_CRITERIA") and _passes(
        review, "result", "run.paired"
    )
    capabilities = {}
    for family in FAMILIES:
        rates = report["families"].get(family, {}).get("rates", {}) if report else {}
        score = rates.get("correct")
        criteria = "NOT_MEASURED"
        if score and score["denominator"] and evaluated:
            criteria = (
                "MET"
                if score["numerator"] * 1_000_000 >= (floor * score["denominator"])
                else "BELOW_CRITERIA"
            )
        capabilities[family] = {
            "frozen_coverage": "RECORDED" if _passes(review, "scope.coverage") else "PENDING",
            "independently_evaluated": "RECORDED" if evaluated else "PENDING",
            "human_approved": "PENDING",
            "min_correct_ppm": floor,
            "observed_correct_ppm": score["rate_ppm"] if score else None,
            "criteria": criteria,
        }
    return capabilities
