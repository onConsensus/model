"""Invented failures and invented plans.

Run `python tests/gap/bundles.py` to rewrite the committed fixtures; a test
fails if they differ from what this file builds. No number here was measured,
although the files say MEASURED where the rules need it to be shown.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import oc_testing
from oc.core.canonical import digest_bytes, pretty
from oc.gap.analysis import REPAIRS, STAGES, USES, analyse
from oc.gap.memo import write_memo

ROOT = oc_testing.FIXTURES / "gap"
NOW = "2026-01-20T12:00:00Z"


def name(text: str) -> str:
    return digest_bytes(f"synthetic {text}".encode())


def failure(
    number: int, fault: str | None, unknown: tuple[str, ...] = (), **changes: Any
) -> dict[str, Any]:
    stages = dict.fromkeys(STAGES, "OK") | dict.fromkeys(unknown, "UNKNOWN")
    if fault:
        stages[fault] = "FAULT"
    return {
        "case_digest": name(f"case {number}"),
        "study_digest": name(f"study {number}"),
        "family": "engineering",
        "outcome": "INCORRECT",
        "stages": stages,
    } | changes


def observations(failures: list[dict[str, Any]], **changes: Any) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "split": "development",
        "basis": "MEASURED",
        "evidence_digest": name("report"),
        "cases": 60,
        "failures": failures,
    } | changes


def mixed() -> dict[str, Any]:
    """Mostly retrieval, a few of reasoning and one that nobody explained."""
    faults = ["retrieval"] * 12 + ["reasoning"] * 4 + ["parsing"]
    failures = [failure(number, fault) for number, fault in enumerate(faults)]
    failures.append(failure(99, "reasoning", ("retrieval",)))
    return observations(failures)


def result(before: int = 15, after: int = 45, **changes: Any) -> dict[str, Any]:
    return {
        "basis": "MEASURED", "comparison_digest": name("comparison"), "tasks": 60,
        "baseline_verified": before, "option_verified": after,
    } | changes  # fmt: skip


def option(kind: str, **changes: Any) -> dict[str, Any]:
    """An option with everything in order."""
    stage = {"workflow_change": "reasoning", "runtime_upgrade": "reasoning"}
    stages = [] if kind == "private_storage" else [stage.get(kind) or sorted(REPAIRS[kind])[0]]
    return {
        "option_id": kind.replace("_", "-"),
        "kind": kind,
        "stages": stages,
        "one_time_microusd": 100_000_000,
        "monthly_microusd": 10_000_000,
        "person_minutes": 600,
        "rights": [
            {"action": use.value, "result": "ALLOW", "decision_digest": name(use.value)}
            for use in USES.get(kind, ())
        ],
        "result": None if kind == "private_storage" else result(),
        "sanitization_digest": name("clean") if kind == "private_storage" else None,
        "counterevidence": ["SMALL_SAMPLE"],
        "rollback_owner_ref": "owner-one",
    } | changes


def plan(analysis: dict[str, Any], options: list[dict[str, Any]], **changes: Any) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "plan_id": "synthetic-plan",
        "analysis_digest": analysis["analysis_digest"],
        "written_on": "2026-01-19T00:00:00Z",
        "expires": "2026-04-19T00:00:00Z",
        "budget_microusd": 1_000_000_000,
        "horizon_months": 6,
        "tasks_per_month": 100,
        "minute_microusd": 1_000_000,
        "value_per_verified_task_microusd": 10_000_000,
        "options": options,
    } | changes


def build() -> dict[str, bytes]:
    held = mixed()
    analysis = analyse(held)
    retrieval = option("retrieval_improvement")
    unknown = [{"action": "train", "result": "UNKNOWN", "decision_digest": None}]
    adaptation = option("model_adaptation", rights=unknown, result=None)
    plans = {
        "retrieval": plan(analysis, [retrieval, option("private_storage")]),
        "zero_budget": plan(analysis, [retrieval], budget_microusd=0),
        "negative_case": plan(analysis, [retrieval], value_per_verified_task_microusd=1_000_000),
        "adaptation": plan(analysis, [adaptation]),
    }
    files = {"observations.json": held, "analysis.json": analysis}
    for folder, document in plans.items():
        files[f"{folder}/plan.json"] = document
        files[f"{folder}/memo.json"] = write_memo(analysis, document, NOW)
    return {path: pretty(data).encode() for path, data in files.items()}


if __name__ == "__main__":
    oc_testing.write_tree(ROOT, build())
