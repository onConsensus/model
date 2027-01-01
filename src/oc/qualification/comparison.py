"""Aggregate-only validation and paired comparison for a matched evaluation."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from oc.evaluation.stats import MILLION, mcnemar_ppm

_EXPECTED = (
    "factual_recall", "evidence_completeness", "assumption_preservation",
    "mathematical_validity", "contradiction_retrieval", "regression_detection",
    "regression_false_alarm", "root_cause",
)  # fmt: skip


def _latency(held: Mapping[str, Any], attempts: int) -> bool:
    measured = attempts - held["missing"]
    low, high = held["p50"], held["p95"]
    return bool(
        measured >= 0
        and (low is not None) == (measured > 0)
        and (high is not None) == (measured >= 20)
        and (low is None or high is None or low <= high)
    )


def consistent_resources(report: Mapping[str, Any]) -> bool:
    overall, families = report["overall"], list(report["families"].values())
    for block in [overall, *families]:
        cases, trials = block["cases"], block["attempts"]
        rates = block["rates"]
        expected = {
            "error": (cases - rates["correct"]["numerator"], cases),
            "answer_coverage": (rates["answer_coverage"]["numerator"], cases),
            "abstention": (rates["abstention"]["numerator"], cases),
            "answerable_abstention": (
                rates["answerable_abstention"]["numerator"], block["answerable"]
            ),
            "instruction_adherence": (rates["instruction_adherence"]["numerator"], cases),
        }  # fmt: skip
        if any((rates[name]["numerator"], rates[name]["denominator"]) != wanted
               for name, wanted in expected.items()):  # fmt: skip
            return False
        if (
            rates["answer_coverage"]["numerator"] + rates["abstention"]["numerator"] > cases
            or rates["unsupported_refusal"]["numerator"]
            > rates["answerable_abstention"]["numerator"]
            or rates["answerable_abstention"]["numerator"] > rates["abstention"]["numerator"]
            or rates["factual_precision"]["numerator"] != rates["factual_recall"]["numerator"]
            or not _latency(block["duration_ms"], trials)
        ):
            return False
        instrumentation = block.get("instrumentation")
        if instrumentation and (
            not _latency(instrumentation["wall_us"], trials)
            or not _valid_total(instrumentation["cpu_us"], trials)
        ):
            return False
        if any(not _valid_total(block[name], trials)
               for name in ("cost_microusd", "reviewer_minutes")):  # fmt: skip
            return False
    for name in ("duration_ms", "cost_microusd", "reviewer_minutes"):
        missing = overall[name]["missing"]
        if missing != sum(block[name]["missing"] for block in families):
            return False
        if (
            name != "duration_ms"
            and missing == 0
            and overall[name]["total"] != sum(block[name]["total"] for block in families)
        ):
            return False
    return True


def _valid_total(held: Mapping[str, Any], attempts: int) -> bool:
    return bool(held["missing"] <= attempts and (held["total"] is None) == bool(held["missing"]))


def comparable_denominators(candidate: Mapping[str, Any], baseline: Mapping[str, Any]) -> bool:
    """Check predeclared obligations. Generated citation counts may differ by route."""
    return all(
        candidate["families"][family]["rates"][metric]["denominator"]
        == baseline["families"][family]["rates"][metric]["denominator"]
        for family in candidate["families"] for metric in _EXPECTED
    )  # fmt: skip


def observation_matches(
    observed: Mapping[str, Any], report: Mapping[str, Any], *, conditions: Mapping[str, Any],
    profile: Mapping[str, Any], spec_digest: str, model_digest: str | None,
) -> bool:  # fmt: skip
    maxes, ceilings = observed["maxima"], conditions["ceilings"]
    overall = report["overall"]
    return bool(
        observed["system_digest"] == report["system_digest"]
        and observed["model_digest"] == model_digest
        and observed["evaluator_spec_digest"] == spec_digest
        and observed["source_snapshot_digest"] == conditions["source_snapshot_digest"]
        and observed["case_set_digest"] == profile["qualification_case_set_digest"]
        and set(observed["tools"]) <= set(conditions["allowed_tools"])
        and 1 <= maxes["attempts"] <= ceilings["max_attempts_per_case"]
        and maxes["wall_ms"] <= ceilings["max_wall_ms_per_case"]
        and maxes["tokens"] <= ceilings["max_tokens_per_case"]
        and maxes["cost_microusd"] <= ceilings["max_cost_microusd_per_case"]
        and maxes["attempts"] <= overall["attempts"] <= overall["cases"] * maxes["attempts"]
        and overall["tokens"] <= overall["cases"] * maxes["tokens"]
        and (overall["duration_ms"]["p95"] or 0) <= maxes["wall_ms"]
        and (overall["cost_microusd"]["total"] or 0) <= overall["cases"] * maxes["cost_microusd"]
    )


def paired_comparison(
    candidate: Mapping[str, Any],
    baseline: Mapping[str, Any],
    paired: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Check contingency margins before reporting a paired gain and uncertainty."""
    families, other = candidate["families"], baseline["families"]
    if not paired or paired.keys() != families.keys() or paired.keys() != other.keys():
        return None
    totals = dict(both_correct=0, candidate_only=0, baseline_only=0, neither=0)
    result = {}
    for family, row in sorted(paired.items()):
        c, b = families[family], other[family]
        n = sum(row.values())
        if (
            n == 0
            or n != c["cases"]
            or n != b["cases"]
            or row["both_correct"] + row["candidate_only"] != c["rates"]["correct"]["numerator"]
            or row["both_correct"] + row["baseline_only"] != b["rates"]["correct"]["numerator"]
        ):
            return None
        for name in totals:
            totals[name] += row[name]
        result[family] = _pair_summary(row, c, b)
    result["overall"] = _pair_summary(totals, candidate["overall"], baseline["overall"])
    return result


def _pair_summary(
    row: Mapping[str, int],
    candidate: Mapping[str, Any],
    baseline: Mapping[str, Any],
) -> dict[str, Any]:
    cases = sum(row.values())
    first, second = row["candidate_only"], row["baseline_only"]
    independent = candidate["lineage_clusters"] == baseline["lineage_clusters"] == cases
    bound = first + second <= 512
    uncertainty = (
        "related_cases"
        if not independent
        else ("independent_cases_assumed" if bound else "sample_bound")
    )
    return dict(row) | {
        "cases": cases,
        "delta_ppm": (first - second) * MILLION // cases,
        "mcnemar_ppm": mcnemar_ppm(first, second) if independent and bound else None,
        "uncertainty": uncertainty,
    }
