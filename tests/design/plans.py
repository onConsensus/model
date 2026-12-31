"""Invented study plans. Nothing here describes a real study.

Run `python tests/design/plans.py` to rewrite the committed fixture; a test fails
if it differs.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import oc_testing
from oc.core.canonical import pretty
from oc.design.cases import case_ledger, plan_digest

FIXTURE = oc_testing.FIXTURES / "design"
REGISTERED = "2026-01-05T00:00:00Z"
SCORED = "2026-01-10T00:00:00Z"
REVISION = "git:" + "b" * 40


def _factor(name: str, *levels: str | int, digits: int = 0) -> dict[str, Any]:
    return {"name": name, "levels": list(levels), "range": None, "digits": digits}


def _span(name: str, start: int, stop: int, digits: int) -> dict[str, Any]:
    span = {"from": start, "to": stop, "step": 1}
    return {"name": name, "levels": None, "range": span, "digits": digits}


def sampled() -> dict[str, Any]:
    """A randomized, clustered simulation with a power calculation."""
    return {
        "schema_version": "1.0",
        "study": "synthetic-queue",
        "version": 1,
        "class": "confirmatory",
        "question": "Does a second counter shorten the wait in an invented shop?",
        "hypothesis": {
            "statement": "Two counters give a shorter mean wait than one.",
            "null": "The mean waits are equal.",
            "refuted_by": "The interval for the difference contains 0 or lies above it.",
        },
        "estimand": {
            "quantity": "difference of mean waits, two counters minus one",
            "unit": "minutes",
            "population": "simulated days of the invented arrival model",
            "frame": "simulated days of the invented arrival model",
        },
        "unit": {"experimental": "day", "observation": "customer", "clustered_by": "day"},
        "factors": [
            {"name": "counters", "role": "treatment", "meaning": "open counters"},
            {"name": "day", "role": "block", "meaning": "simulated day"},
        ],
        "treatments": ["one", "two"],
        "baseline": "one",
        "contrasts": 1,
        "controls": [
            {"name": "same-arm", "kind": "negative", "expected": "one against one differs by 0"},
            {"name": "closed-form", "kind": "oracle", "expected": "agrees with queueing theory"},
        ],
        "allocation": {
            "method": "randomized",
            "rule": "each day draws its arrivals once and serves them under both arms",
            "seed_rule": "SHA-256 of the registering commit and the day",
        },
        "repeats": {"per_case": 1, "independent": True, "seeds": "fresh"},
        "cases": {
            "kind": "sample",
            "planned_cases": 41,
            "grids": [
                {
                    "factors": [_factor("counters", "one", "two"), _span("day", 1, 20, 2)],
                    "constraints": [],
                    "case_id": "{counters}-d{day}",
                    "pair_id": "d{day}",
                    "split": "confirmation",
                    "negative_control": False,
                }
            ],
            "listed": [
                {
                    "case_id": "control-one-one",
                    "pair_id": None,
                    "split": "confirmation",
                    "negative_control": True,
                    "params": {"counters": "one"},
                }
            ],
        },
        "size": {
            "basis": "power",
            "justification": "20 paired days detect one minute at a spread of 1.5 minutes",
            "power_not_applicable": None,
            "alpha": "0.05",
            "power": "0.8",
            "smallest_effect": "1",
            "target_half_width": None,
        },
        "uncertainty": {
            "source": "monte_carlo",
            "method": "t interval over day means",
            "confidence": "0.95",
            "clustered_by": "day",
        },
        "endpoints": [
            {
                "name": "mean-wait",
                "role": "primary",
                "denominator": "customers served",
                "rule": "supported if the whole interval is below 0",
            }
        ],
        "multiplicity": {
            "family_size": 1,
            "correction": "none",
            "justification": "one primary endpoint and one contrast",
        },
        "stopping": {
            "kind": "fixed",
            "interim_looks": 0,
            "outcome_dependent": False,
            "adjustment": None,
            "rule": "all planned days run once",
        },
        "exclusions": [],
        "missingness": {
            "failed": "stays in the plan and blocks the result",
            "missing": "blocks the result",
            "censored": "counts as waiting until closing time",
            "zero_response": "a day without customers has no mean and is reported",
        },
        "exposure": {"data": "unseen", "holdouts": [{"id": "days-1-20", "scored_by": []}]},
        "supersedes": None,
        "replicates": None,
    }


def sweep() -> dict[str, Any]:
    """An exhaustive sweep of 122 blocks: 2 x 2 x 31, less 2 that do not exist."""
    grid = {
        "factors": [
            _factor("load", 30, 31),
            _factor("lanes", 3, 4),
            _span("step", 0, 30, 2),
        ],
        "constraints": [{"factor": "step", "relation": "lt", "other": "load"}],
        "case_id": "w{load}-n{lanes}-h{step}",
        "pair_id": None,
        "split": "evaluation",
        "negative_control": False,
    }
    unit = {"experimental": "block", "observation": "block", "clustered_by": None}
    return sampled() | {
        "study": "synthetic-sweep",
        "unit": unit,
        "allocation": {
            "method": "every_combination",
            "rule": "every rule sees every block",
            "seed_rule": None,
        },
        "repeats": {"per_case": 1, "independent": True, "seeds": "none"},
        "cases": {"kind": "exhaustive", "planned_cases": 122, "grids": [grid], "listed": []},
        "size": {
            "basis": "enumeration",
            "justification": "every block of the declared grid",
            "power_not_applicable": "nothing is sampled, so there is no sampling error to size",
            "alpha": None,
            "power": None,
            "smallest_effect": None,
            "target_half_width": None,
        },
        "uncertainty": {
            "source": "none",
            "method": None,
            "confidence": None,
            "clustered_by": None,
        },
        "exposure": {"data": "unseen", "holdouts": []},
    }


def record(plan: dict[str, Any], scored: str | None = None) -> dict[str, Any]:
    return {
        "study": plan["study"],
        "version": plan["version"],
        "plan_digest": plan_digest(plan),
        "registered_at": REGISTERED,
        "revision": REVISION,
        "first_result_at": scored,
        "holdouts": [holdout["id"] for holdout in plan["exposure"]["holdouts"]],
    }


def outcomes(plan: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"case_id": case["case_id"], "attempt": 1, "state": "completed", "reason": None}
        for case in case_ledger(plan)["cases"]
    ]


def successor(before: dict[str, Any] | None = None) -> dict[str, Any]:
    """Version 2 of the sampled plan, with its one change declared."""
    before = sampled() if before is None else before
    changed = before["stopping"] | {"rule": "all planned days run once, in order"}
    return before | {
        "version": 2,
        "stopping": changed,
        "supersedes": {
            "version": 1,
            "digest": plan_digest(before),
            "reason": "the order of the days was not stated",
            "changes": ["stopping"],
        },
    }


def scored_lineage() -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    """The predecessor was scored before its amendment and neither names a holdout."""
    earlier = sampled()
    earlier["exposure"]["holdouts"] = []
    later = successor(earlier)
    records = [
        record(earlier, SCORED),
        record(later) | {"registered_at": "2026-01-20T00:00:00Z"},
    ]
    return earlier, later, records


def fixture() -> dict[str, bytes]:
    rows = outcomes(sweep())
    earlier, later, history = scored_lineage()
    documents = {
        "sampled.json": sampled(),
        "sampled-v2.json": successor(),
        "sweep.json": sweep(),
        "registrations.json": {
            "schema_version": "1.0",
            "records": [record(sampled()), record(sweep())],
        },
        "outcomes-complete.json": {"schema_version": "1.0", "rows": rows},
        # Only the first cell ran: 30 of 122 blocks.
        "outcomes-subgrid.json": {"schema_version": "1.0", "rows": rows[:30]},
        "scored-plan.json": earlier,
        "scored-amendment.json": later,
        "scored-registrations.json": {"schema_version": "1.0", "records": history},
    }
    return {name: pretty(document).encode() for name, document in documents.items()}


if __name__ == "__main__":
    oc_testing.write_tree(FIXTURE, fixture())
