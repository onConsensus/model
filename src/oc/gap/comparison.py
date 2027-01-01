"""Scientific and economic inputs from paired, non-held-out observations."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from oc.core.errors import OcError
from oc.evaluation.stats import MILLION, rate
from oc.gap.analysis import check_seal
from oc.gap.reasons import GapReason as R


def measure(comparison: Any) -> dict[str, Any]:
    """Summarize a paired aggregate. A digest commits to supplied evidence."""
    check_seal("comparison", comparison)
    if comparison["split"] not in ("development", "operations"):
        raise OcError(R.GAP_HELD_OUT, "held-out results cannot inform a repair")
    baseline, option = comparison["baseline"], comparison["option"]
    tasks = comparison["tasks"]
    wins, losses = comparison["option_only_verified"], comparison["baseline_only_verified"]
    both = comparison["both_verified"]
    if wins + losses + both + comparison["neither_verified"] != tasks or any(
        arm["attempted"] > tasks
        or arm["supported_citations"] > arm["citations"]
        or verified + arm["unscorable"] > arm["attempted"]
        or arm["critical_failures"] > arm["attempted"]
        for arm, verified in ((baseline, both + losses), (option, both + wins))
    ):
        raise OcError(R.GAP_DOCUMENT_INVALID, "inconsistent comparison counts")
    if (
        baseline["evidence_digest"] == option["evidence_digest"]
        or baseline["cohort_digest"] != option["cohort_digest"]
        or baseline["conditions_digest"] != option["conditions_digest"]
    ):
        raise OcError(
            R.GAP_COMPARISON_MISMATCH, "comparison arms differ in scope or reuse a report"
        )

    def precision(arm: Mapping[str, Any]) -> dict[str, Any]:
        return rate(arm["supported_citations"], arm["citations"])

    # Conservative difference of the paired win/loss marginal Wilson limits.
    # This is an approximate bound and depends on independent cases.
    win_rate, loss_rate = rate(wins, tasks), rate(losses, tasks)
    low = (win_rate["low_ppm"] or 0) - (loss_rate["high_ppm"] or 0)
    return {
        "comparison_digest": comparison["comparison_digest"],
        "gain_ppm": (wins - losses) * MILLION // tasks,
        "lower_gain_ppm": low,
        "baseline_citation": precision(baseline),
        "option_citation": precision(option),
        **{
            f"{side}_{metric}": arm[metric]
            for side, arm in (("baseline", baseline), ("option", option))
            for metric in ("p95_ms", "peak_memory_bytes")
        },
    }


def matches(result: Mapping[str, Any], analysis: Mapping[str, Any]) -> bool:
    comparison = result.get("comparison")
    if comparison is None:
        return False
    baseline = comparison["baseline"]
    tasks = comparison["tasks"]
    return bool(
        result["comparison_digest"] == comparison["comparison_digest"]
        and result["basis"] == comparison["basis"]
        and result["tasks"] == tasks == analysis["cases"]
        and result["baseline_verified"] <= tasks - analysis["failures"]
        and result["baseline_verified"]
        == comparison["both_verified"] + comparison["baseline_only_verified"]
        and result["option_verified"]
        == comparison["both_verified"] + comparison["option_only_verified"]
        and baseline["cohort_digest"] == analysis.get("cohort_digest")
        and baseline["system_digest"] == analysis.get("system_digest")
        and baseline["evidence_digest"] == analysis.get("evidence_digest")
        and comparison["split"] == analysis.get("split")
    )


def complete(comparison: Mapping[str, Any]) -> bool:
    return all(
        comparison[side]["attempted"] == comparison["tasks"] and comparison[side]["unscorable"] == 0
        for side in ("baseline", "option")
    )
