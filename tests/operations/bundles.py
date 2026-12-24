"""Builds an invented event log and the reports made from it.

Run `python tests/operations/bundles.py` to rewrite the committed fixtures; a
test fails if they differ from what this file builds.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import oc_testing
from oc.core.canonical import canonical_bytes, digest_bytes, pretty
from oc.evaluation.taxonomy import FAMILIES
from oc.operations.metrics import summarize
from oc.operations.render import markdown

ROOT = oc_testing.FIXTURES / "operations" / "week"
DAY = "2026-01-15T00:00:00Z"


def name(text: str) -> str:
    """A digest of an invented name. No event holds the name itself."""
    return digest_bytes(f"synthetic {text}".encode())


POLICY, MODEL, INDEX = name("policy"), name("model"), name("index")


def limits(**changes: Any) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "max_cost_microusd_per_day": 10_000,
        "max_cost_microusd_per_attempt": 4_000,
        "max_tokens_per_day": 100_000,
        "max_attempts_per_task": 3,
        "max_consecutive_failures": 3,
        "retention_days": 30,
        "retention_review_digest": None,
    } | changes


def event(task: str = "task", attempt: int = 1, **changes: Any) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "task_digest": name(task),
        "attempt": attempt,
        "recorded_on": DAY,
        "family": "engineering",
        "route_kind": "MODEL",
        "destination": "local",
        "revisions": {"model": MODEL, "index": INDEX, "policy": POLICY, "sources": name("sources")},
        "duration_ms": 900,
        "calls": 1,
        "tokens": 1200,
        "cost_microusd": 1000,
        "resources": {"peak_memory_bytes": 4_000_000_000, "energy_millijoules": None},
        "outcome": "UNVERIFIED",
        "verification_digest": None,
        "review": {"minutes": None, "corrected": None},
        "quality": None,
        "reproduction": None,
        "change": None,
        "incident_class": None,
    } | changes


def reviewed(
    outcome: str = "VERIFIED", minutes: int = 6, corrected: bool = False
) -> dict[str, Any]:
    return {
        "outcome": outcome,
        "verification_digest": name("review"),
        "review": {"minutes": minutes, "corrected": corrected},
        "quality": {
            "assertions": 4, "unsupported_assertions": int(corrected), "citations": 5,
            "incorrect_citations": 0, "false_assurances": 0,
        },
    }  # fmt: skip


def change(decision: str = "ACCEPTED", **changes: Any) -> dict[str, Any]:
    return {
        "build": "PASS",
        "regression": "NONE",
        "decision": decision,
        "decision_digest": None if decision == "PENDING" else name("decision"),
        "escaped_critical": None,
    } | changes


def week() -> list[dict[str, Any]]:
    """Thirty invented tasks over five days, with retries, refusals and one incident."""
    events: list[dict[str, Any]] = []
    families = list(FAMILIES)
    for number in range(30):
        task, family = f"week-{number}", families[number % 6]
        base: dict[str, Any] = {
            "family": family,
            "recorded_on": f"2026-01-{12 + number % 5:02d}T00:00:00Z",
            "duration_ms": 700 + 37 * number,
            "cost_microusd": 800 + 20 * number,
        }
        attempt = 1
        if number % 7 == 3:  # a crash that was paid for
            events.append(event(task, 1, **base | {"outcome": "FAILED", "tokens": 400}))
            attempt = 2
        if number % 5 == 4:
            base |= {"outcome": "ABSTAINED"}
        elif number % 10 == 7:
            base |= reviewed("REJECTED", 11, corrected=True)
        else:
            base |= reviewed(corrected=number % 9 == 2)
        if family == "engineering":
            rejected = base["outcome"] != "VERIFIED"
            base["change"] = change(
                "REJECTED" if rejected else "ACCEPTED",
                regression="FOUND" if rejected else "NONE",
                escaped_critical=None if rejected or number > 16 else False,
            )
        if family == "scientific_research":
            result = "MATCHED" if number < 18 else "INCONCLUSIVE"
            base["reproduction"] = {"authorization_digest": name("run"), "result": result}
        if number == 20:
            base["incident_class"] = "FABRICATED_EVIDENCE"
        events.append(event(task, attempt, **base))
    return events


def build() -> dict[str, bytes]:
    events = week()
    summary = summarize(events, limits())
    return {
        "events.jsonl": b"".join(canonical_bytes(item) + b"\n" for item in events),
        "limits.json": pretty(limits()).encode(),
        "summary.json": pretty(summary).encode(),
        "summary.md": markdown(summary).encode(),
    }


if __name__ == "__main__":
    oc_testing.write_tree(ROOT, build())
