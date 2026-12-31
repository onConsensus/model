"""Plan a capacity comparison and summarize its samples.

Planning is a dry run. Summaries keep failed attempts, never mix cold with warm
or simulated with measured, and never recommend a model.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import SCHEMA_VERSION, check_version
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.runtime.reasons import RuntimeReason as R

INPUT_TOKENS = (4096, 16384, 32768)
OUTPUT_TOKENS = 512
SESSIONS = (1, 2)
SAMPLES_PER_CELL = 20  # the fewest for which a nearest-rank p95 is not the maximum
METRICS = (
    "cost_microusd", "energy_millijoules", "first_token_ms", "load_ms",
    "output_tokens_per_1000s", "peak_memory_bytes", "quality_passed", "total_ms",
)  # fmt: skip

WORKLOAD = {
    "generate": "grounded_answers",
    "embed": "candidate_recall",
    "rerank": "ranking_quality",
}


def plan_capacity(candidates: Any) -> dict[str, Any]:
    """The full matrix, including cells that cannot run and why."""
    check_version(candidates)
    validate(candidates, "v1/runtime/candidates.schema.json")
    ids = {candidate["candidate_id"] for candidate in candidates["candidates"]}
    if len(ids) != len(candidates["candidates"]):
        raise OcError(R.RUNTIME_SAMPLE_INVALID, "candidate IDs must be unique")
    cells: list[dict[str, Any]] = []
    for candidate in sorted(candidates["candidates"], key=lambda item: str(item["candidate_id"])):
        name, limit = candidate["candidate_id"], candidate["claimed_context_tokens"]
        output = OUTPUT_TOKENS if candidate["kind"] == "generate" else 0
        paths = ("cold", "warm") if candidate["hosting"] == "local" else ("not_applicable",)
        for tokens in INPUT_TOKENS:
            if limit is None:
                support, codes = "UNKNOWN", [R.RUNTIME_CONTEXT_UNKNOWN.value]
            elif tokens + output > limit:
                support, codes = "UNSUPPORTED", [R.RUNTIME_CONTEXT_EXCEEDED.value]
            else:
                support, codes = "CLAIMED", []
            for sessions in SESSIONS:
                for path in paths:
                    cells.append(
                        {
                            "cell_id": f"{name}.in{tokens}.s{sessions}.{path}",
                            "candidate_id": name,
                            "input_tokens": tokens,
                            "sessions": sessions,
                            "path": path,
                            "output_limit_tokens": output,
                            "workload": WORKLOAD[candidate["kind"]],
                            "support": support,
                            "reason_codes": codes,
                        }
                    )
    body = {
        "schema_version": SCHEMA_VERSION,
        "candidates_digest": digest_object("model_candidates", candidates),
        "input_tokens": list(INPUT_TOKENS),
        "output_tokens": OUTPUT_TOKENS,
        "samples_per_cell": SAMPLES_PER_CELL,
        "metrics": list(METRICS),
        "baseline": "exact_retrieval",
        "cells": cells,
        "consent": {"download": False, "live_inference": False, "spend": False},
    }
    plan = body | {"plan_digest": digest_object("capacity_plan", body)}
    validate(plan, "v1/runtime/capacity_plan.schema.json")
    return plan


def percentile(values: Sequence[int], percent: int) -> int | None:
    """Nearest-rank percentile. p95 needs 20 values; fewer give None."""
    if not values or (percent > 50 and len(values) * (100 - percent) < 100):
        return None
    rank = -(-len(values) * percent // 100)
    return sorted(values)[rank - 1]


def _summary(samples: Sequence[dict[str, Any]], name: str) -> dict[str, int | None]:
    values = [item[name] for item in samples if item[name] is not None]
    return {"p50": percentile(values, 50), "p95": percentile(values, 95)}


def summarize(plan: Any, samples: Sequence[Any]) -> dict[str, Any]:
    """Coverage and distributions for each planned cell."""
    validate(plan, "v1/runtime/capacity_plan.schema.json")
    if not isinstance(samples, list | tuple):
        raise OcError(R.RUNTIME_SAMPLE_INVALID, "samples must be an array")
    body = {key: value for key, value in plan.items() if key != "plan_digest"}
    if digest_object("capacity_plan", body) != plan["plan_digest"]:
        raise OcError(R.RUNTIME_SAMPLE_INVALID, "the plan was changed")
    planned = {cell["cell_id"]: cell for cell in plan["cells"]}
    if len(planned) != len(plan["cells"]) or plan["samples_per_cell"] < SAMPLES_PER_CELL:
        raise OcError(R.RUNTIME_SAMPLE_INVALID, "invalid cell IDs or minimum sample count")
    by_cell: dict[str, list[dict[str, Any]]] = {name: [] for name in planned}
    supported = {name for name, cell in planned.items() if cell["support"] != "UNSUPPORTED"}
    for sample in samples:
        check_version(sample)
        validate(sample, "v1/runtime/sample.schema.json")
        if sample["plan_digest"] != plan["plan_digest"] or sample["cell_id"] not in supported:
            raise OcError(R.RUNTIME_SAMPLE_INVALID, "the sample belongs to no runnable cell")
        cell = planned[sample["cell_id"]]
        limit = cell.get("output_limit_tokens", plan["output_tokens"])
        needed: tuple[str, ...] = ("total_ms", "prompt_tokens", "output_tokens")
        if limit:
            needed += ("first_token_ms",)
        if sample["outcome"] == "OK" and any(sample[name] is None for name in needed):
            raise OcError(R.RUNTIME_SAMPLE_INVALID, "a successful sample lacks a measurement")
        by_cell[sample["cell_id"]].append(sample)

    cells: list[dict[str, Any]] = []
    for cell in plan["cells"]:
        held = by_cell[cell["cell_id"]]
        if len({(s["artifact_digest"], s["machine"]) for s in held}) > 1:
            raise OcError(R.RUNTIME_SAMPLE_INVALID, "a cell mixes artifacts or machines")
        measured = [s for s in held if s["basis"] == "MEASURED"]
        completed = [s for s in measured if s["outcome"] == "OK"]
        limit = cell.get("output_limit_tokens", plan["output_tokens"])
        done = [
            s
            for s in completed
            if s["prompt_tokens"] == cell["input_tokens"]
            and s["output_tokens"] <= limit
            and (s["first_token_ms"] is None or s["first_token_ms"] <= s["total_ms"])
        ]
        rates = [
            s["output_tokens"] * 1_000_000 // s["total_ms"]
            for s in done
            if s["output_tokens"] and s["total_ms"]
        ]
        memory = [s["peak_memory_bytes"] for s in measured if s["peak_memory_bytes"] is not None]
        costs = [s["cost_microusd"] for s in measured]
        scored = [s["quality_passed"] for s in done if s["quality_passed"] is not None]
        cells.append(
            {
                "cell_id": cell["cell_id"],
                "attempts": len(measured),
                "succeeded": len(done),
                "mismatched_samples": len(completed) - len(done),
                "simulated": len(held) - len(measured),
                "complete": len(done) >= plan["samples_per_cell"],
                "load_ms": _summary(done, "load_ms"),
                "first_token_ms": _summary(done, "first_token_ms"),
                "total_ms": _summary(done, "total_ms"),
                "output_tokens_per_1000s": {
                    "p50": percentile(rates, 50),
                    # The slow tail is what matters for a rate.
                    "p95": -slow
                    if (slow := percentile([-r for r in rates], 95)) is not None
                    else None,
                },
                "max_memory_bytes": max(memory, default=None),
                "energy_millijoules": _summary(done, "energy_millijoules"),
                # Failed attempts cost money too. One unknown cost makes the sum unknown.
                "cost_microusd": sum(costs) if costs and None not in costs else None,
                "quality": {"scored": len(scored), "passed": sum(scored)},
            }
        )
    missing = [c["cell_id"] for c in cells if c["cell_id"] in supported and not c["complete"]]
    codes = [R.RUNTIME_NOT_MEASURED.value] if missing else []
    if any(cell["mismatched_samples"] for cell in cells):
        codes.append(R.RUNTIME_SAMPLE_SHAPE_MISMATCH.value)
    report_body = {
        "schema_version": SCHEMA_VERSION,
        "plan_digest": plan["plan_digest"],
        "cells": cells,
        "missing_cells": missing,
        "recommendation": None,
        "reason_codes": codes,
    }
    report = report_body | {"report_digest": digest_object("capacity_report", report_body)}
    validate(report, "v1/runtime/capacity_report.schema.json")
    return report
