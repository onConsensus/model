"""Plan corrective comparisons and inspect study-blocked results offline."""

from __future__ import annotations

from collections import Counter
from typing import Any

from oc.core.contracts import SCHEMA_VERSION, parse_time
from oc.core.errors import OcError
from oc.evaluation.stats import mcnemar_ppm
from oc.gap.analysis import analyse, attribute, check_seal, seal
from oc.gap.comparison import complete, measure
from oc.gap.reasons import GapReason as R

# Each control changes one thing before we invest in a new architecture.
_CONTROLS = {
    "review_design": "independent_rubric_review",
    "execution": "replay_fixed_budget",
    "missing_source": "approved_source_inventory",
    "eligibility": "review_exact_scope",
    "stale_revision": "pin_current_source",
    "parsing": "compare_exact_source_spans",
    "tool_selection": "supply_authorized_tool",
    "retrieval": "supply_required_local_evidence",
    "citation_support": "verify_exact_locators",
    "verification": "run_deterministic_check",
    "reasoning": "compare_with_evidence_and_tools",
    "unattributed": "inspect_first_unknown_stage",
}
_ARMS = {
    "retrieval": ("frozen_foundation", "retrieval_only"),
    "tool_selection": ("frozen_foundation", "specialist_router"),
    "verification": ("frozen_foundation", "typed_verifier"),
    "reasoning": ("deterministic", "frozen_foundation", "typed_verifier", "specialist_router"),
}
_ADAPTED = frozenset({"supervised_fine_tune", "lora", "qlora", "distilled"})


def roadmap(observations: Any) -> dict[str, Any]:
    """Turn observed failure stages into a deterministic engineering queue."""
    analysis = analyse(observations)
    symptoms: dict[str, Counter[str]] = {}
    for failure in observations["failures"]:
        stage, _ = attribute(failure["stages"])
        symptoms.setdefault(stage, Counter()).update(failure.get("symptoms", ()))
    clusters = sorted(
        analysis["clusters"],
        key=lambda row: (not row["repeated"], -row["studies"], -row["failures"], row["stage"]),
    )
    return seal(
        "roadmap",
        {
            "schema_version": SCHEMA_VERSION,
            "analysis_digest": analysis["analysis_digest"],
            "basis": analysis["basis"],
            "unknown_stages": analysis["unknown_stages"],
            "work": [
                {
                    "stage": row["stage"],
                    "studies": row["studies"],
                    "failures": row["failures"],
                    "symptoms": dict(sorted(symptoms.get(row["stage"], {}).items())),
                    "control": _CONTROLS[row["stage"]],
                    "arms": list(_ARMS.get(row["stage"], ())),
                    "next": (
                        "INSPECT"
                        if row["stage"] == "unattributed" or not row["repeated"]
                        else "FREEZE_COMPARISON"
                    ),
                }
                for row in clusters
            ],
            "adaptation": "REQUIRES_INDEPENDENT_QUALIFICATION_AND_AUTHORIZATION",
            "grants_execution": False,
        },
    )


_PAIR_OUTCOMES = (
    "both_verified",
    "baseline_only_verified",
    "option_only_verified",
    "neither_verified",
)


def assess_trial(protocol: Any, trial: Any) -> dict[str, Any]:
    """Assess one preregistered contrast, using the study as the unit of analysis."""
    check_seal("trial_protocol", protocol)
    check_seal("trial", trial)
    comparison = trial["comparison"]
    measured = measure(comparison)
    frozen, started, finished = (
        parse_time(protocol["frozen_at"]),
        parse_time(trial["started_at"]),
        parse_time(trial["finished_at"]),
    )

    blocks = {row["study_digest"]: set(row["cases"]) for row in protocol["studies"]}
    cohort = set().union(*blocks.values())
    if (
        len(blocks) != len(protocol["studies"])
        or len(cohort) != sum(map(len, blocks.values()))
        or len(cohort) != comparison["tasks"]
        or trial["protocol_digest"] != protocol["trial_protocol_digest"]
        or not frozen < started <= finished
        or comparison["split"] != protocol["split"]
        or comparison["baseline"]["cohort_digest"] != protocol["cohort_digest"]
        or comparison["baseline"]["conditions_digest"] != protocol["conditions_digest"]
        or comparison["baseline"]["system_digest"] != protocol["baseline_system_digest"]
        or comparison["option"]["system_digest"] != protocol["option_system_digest"]
        or protocol["baseline_system_digest"] == protocol["option_system_digest"]
    ):
        raise OcError(R.GAP_COMPARISON_MISMATCH, "comparison differs from the frozen design")

    observed: set[str] = set()
    aggregate: Counter[str] = Counter()
    wins: Counter[str] = Counter()
    for pair in trial["pairs"]:
        study, case, outcome = pair["study_digest"], pair["case_digest"], pair["outcome"]
        if case in observed or case not in blocks.get(study, ()):
            raise OcError(R.GAP_COMPARISON_MISMATCH, "duplicate, unknown or misplaced case")
        observed.add(case)
        aggregate[outcome] += 1
        wins[study] += (outcome == "option_only_verified") - (outcome == "baseline_only_verified")

    missing = len(cohort - observed)
    if any(aggregate[key] > comparison[key] for key in _PAIR_OUTCOMES):
        raise OcError(R.GAP_COMPARISON_MISMATCH, "case evidence disagrees with aggregate counts")

    positive = sum(count > 0 for count in wins.values())
    negative = sum(count < 0 for count in wins.values())
    paired = missing == 0 and complete(comparison)
    p_value = mcnemar_ppm(positive, negative) if paired else None
    option = comparison["option"]
    baseline_citation = measured["baseline_citation"]["rate_ppm"]
    option_citation = measured["option_citation"]["rate_ppm"]
    p95, memory = option["p95_ms"], option["peak_memory_bytes"]
    reasons = []
    if not paired:
        reasons.append("INCOMPLETE_PAIRS")
    if comparison["basis"] != "MEASURED":
        reasons.append("NOT_MEASURED")
    if protocol["option"] in _ADAPTED or protocol["baseline"] in _ADAPTED:
        reasons.append("ADAPTATION_REQUIRES_INDEPENDENT_REVIEW")
    if option["critical_failures"] or comparison["baseline"]["critical_failures"]:
        reasons.append("CRITICAL_FAILURE")
    if len(blocks) < protocol["minimum_studies"]:
        reasons.append("TOO_FEW_STUDIES")
    if (
        p_value is None
        or positive <= negative
        or p_value > protocol["alpha_ppm"]
        or measured["gain_ppm"] < protocol["minimum_gain_ppm"]
    ):
        reasons.append("GAIN_UNCONFIRMED")
    if baseline_citation is None or option_citation is None:
        reasons.append("CITATION_PRECISION_UNKNOWN")
    elif option_citation < max(baseline_citation, protocol["minimum_citation_ppm"]):
        reasons.append("CITATION_REGRESSION")
    if p95 is None or memory is None:
        reasons.append("RESOURCE_USE_UNKNOWN")
    elif p95 > protocol["max_p95_ms"] or memory > protocol["max_peak_memory_bytes"]:
        reasons.append("RESOURCE_LIMIT")

    return seal(
        "trial_report",
        {
            "schema_version": SCHEMA_VERSION,
            "protocol_digest": protocol["trial_protocol_digest"],
            "trial_digest": trial["trial_digest"],
            "basis": comparison["basis"],
            "studies": len(blocks),
            "positive_studies": positive if paired else None,
            "negative_studies": negative if paired else None,
            "sign_test_p_ppm": p_value,
            "missing_pairs": missing,
            "planned_pairs": len(cohort),
            "verified_gain_ppm": measured["gain_ppm"] if p_value is not None else None,
            "baseline_citation": measured["baseline_citation"],
            "option_citation": measured["option_citation"],
            "option_p95_ms": p95,
            "option_peak_memory_bytes": memory,
            "reason_codes": reasons,
            "outcome": "NO_DECISION" if reasons else "REVIEW_COMPARISON",
            "grants_execution": False,
        },
    )
