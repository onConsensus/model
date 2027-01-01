"""Invented aggregated counts. No real study or person is behind them.

Run `python tests/statistics/analyses.py` to rewrite the committed fixture; a
test fails if it differs.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    # This folder shares its name with a standard module, so it must not be searched.
    sys.path[0] = str(Path(__file__).resolve().parents[1])
from statistics import synthetic_cases

import oc_testing
from design import plans
from oc.core.canonical import digest_object, pretty
from oc.design.cases import plan_digest
from oc.statistics.registration import rule_commitment, rule_specification

FIXTURE = oc_testing.FIXTURES / "statistics"
PLAN = "sha256:" + "d" * 64


def _arm(name: str, events: int, total: int) -> dict[str, Any]:
    return {"name": name, "events": events, "total": total, "clusters": None}


def _data(kind: str, **members: Any) -> dict[str, Any]:
    empty = {"kind": kind, "arms": [], "pairs": None, "blocks": None, "bounds": None}
    return empty | members


def rule(supported: tuple[str, str], refuted: tuple[str, str]) -> dict[str, Any]:
    return {
        "id": "H1",
        "unit": "share",
        "supported_if": {"relation": supported[0], "threshold": supported[1]},
        "refuted_if": {"relation": refuted[0], "threshold": refuted[1]},
        "plan_digest": PLAN,
        "frozen_at": "2026-01-05T00:00:00Z",
        "observed_at": "2026-01-10T00:00:00Z",
    }


def base() -> dict[str, Any]:
    """A randomized comparison: 48 of 80 against 56 of 70 (Newcombe 1998, example a)."""
    return {
        "schema_version": "1.0",
        "study": "synthetic-answers",
        "metric": "share of correct answers",
        "unit": "share",
        "claim": {"kind": "causal", "population": "the 150 invented tasks", "horizon": None},
        "observed": {
            "population": "the 150 invented tasks",
            "frame": "all invented tasks",
            "selection": "random",
            "horizon": None,
            "horizon_unit": None,
        },
        "allocation": "randomized",
        "confounders": [],
        "unit_of_analysis": {"observation": "task", "clustered_by": None},
        "error_source": "sampling",
        "confidence": "0.95",
        "family": {"size": 1, "correction": "none"},
        "target_half_width": "0.15",
        "accounting": {"planned": 150, "excluded": [], "missing": 0, "no_response": 0},
        "data": _data("difference", arms=[_arm("old", 48, 80), _arm("new", 56, 70)]),
        "missing_arms": None,
        "rule": rule(("gt", "0"), ("lt", "0")),
    }


def proportion(events: int, total: int, **members: Any) -> dict[str, Any]:
    request = base()
    request["data"] = _data("proportion", arms=[_arm("all", events, total)])
    request["accounting"]["planned"] = total
    request["rule"] = rule(("gt", "0.5"), ("le", "0.5"))
    return request | {"target_half_width": None} | members


def clustered() -> dict[str, Any]:
    """Four clusters of ten rows, very unlike each other: 20 of 40 in all."""
    clusters = [{"events": events, "total": 10} for events in (1, 9, 2, 8)]
    request = proportion(20, 40)
    request["data"]["arms"][0]["clusters"] = clusters
    request["unit_of_analysis"]["clustered_by"] = "site"
    return request


def paired() -> dict[str, Any]:
    request = base()
    pairs = {"both": 20, "only_first": 5, "only_second": 15, "neither": 10}
    request["data"] = _data("paired_difference", pairs=pairs)
    request["accounting"]["planned"] = 50
    return request


def simulated() -> dict[str, Any]:
    """Five independently seeded blocks with the means 1 to 5."""
    request = base()
    request["data"] = _data("mean", blocks=["1", "2", "3", "4", "5"])
    request["accounting"]["planned"] = 5
    request["error_source"] = "monte_carlo"
    request["target_half_width"] = None
    request["rule"] = rule(("gt", "1"), ("lt", "1"))
    return request


def missing_blocks() -> dict[str, Any]:
    """Four observed blocks and three bounded missing blocks."""
    request = simulated()
    request["data"] |= {"blocks": ["8", "6", "6", "6"], "bounds": {"low": "0", "high": "100"}}
    request["accounting"] |= {"planned": 7, "missing": 3}
    request["rule"] = rule(("gt", "0"), ("le", "0"))
    return request


def constant_clusters() -> dict[str, Any]:
    request = clustered()
    request["data"]["arms"][0] |= {
        "events": 0,
        "total": 4,
        "clusters": [{"events": 0, "total": 2}] * 2,
    }
    request["accounting"]["planned"] = 4
    request["rule"] = rule(("lt", "0.001"), ("ge", "0.001"))
    return request


def enumerated() -> dict[str, Any]:
    """Two of five listed cases: a complete count with a negative outcome."""
    request = proportion(2, 5)
    request["error_source"], request["confidence"] = "enumeration", None
    request["observed"]["selection"] = "complete"
    request["rule"] = rule(("ge", "1"), ("lt", "1"))
    return request


def splits() -> dict[str, Any]:
    records = [
        {
            "id": f"case-{number}",
            "split": split,
            "group": f"site-{number}",
            "content_digest": f"sha256:{number:064x}",
        }
        for number, split in enumerate(
            ["development"] * 3 + ["evaluation"] * 2 + ["confirmation"] * 2
        )
    ]
    return {"schema_version": "1.0", "grouped": True, "records": records}


def leaking() -> dict[str, Any]:
    """A renamed copy, a shared site and a case used twice."""
    found = splits()
    records = found["records"]
    records[3]["content_digest"] = records[0]["content_digest"]
    records[4]["group"] = records[1]["group"]
    records[6]["id"] = records[2]["id"]
    return found


def family() -> dict[str, Any]:
    values = {"a": "0.01", "b": "0.04", "c": "0.03", "d": "0.005"}
    tests = [{"name": name, "p_value": value} for name, value in values.items()]
    return {
        "schema_version": "1.0",
        "alpha": "0.05",
        "correction": "holm",
        "planned": 4,
        "tests": tests,
    }


def missing_trials() -> dict[str, Any]:
    """The same difference, but 30 of the 180 planned tasks were lost."""
    request = base()
    request["accounting"] |= {"planned": 180, "missing": 30}
    return request


def registered_analysis() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """A synthetic 20-block analysis whose rule was committed before its results."""
    plan = plans.sampled()
    request = simulated()
    population = plan["estimand"]["population"]
    request |= {"study": plan["study"], "metric": "difference in block means", "unit": "minutes"}
    request["claim"]["population"] = population
    request["observed"] |= {"population": population, "frame": plan["estimand"]["frame"]}
    request["unit_of_analysis"] = {"observation": "customer", "clustered_by": "day"}
    request["data"]["blocks"] = ["4", "3", "2", "3", "4"] * 4
    request["accounting"]["planned"] = 20
    request["rule"]["unit"] = "minutes"
    plan["hypothesis"] |= {
        "statement": "Two counters increase the mean wait by more than one minute.",
        "null": "Two counters increase the mean wait by at most one minute.",
        "refuted_by": "The entire interval lies below one minute.",
    }
    plan["endpoints"][0]["rule"] = "supported if the whole interval is above one minute"
    plan["analysis_rules"] = {"H1": rule_commitment(rule_specification(request))}
    request["rule"]["plan_digest"] = plan_digest(plan)
    history = {"schema_version": "1.0", "records": [plans.record(plan, plans.SCORED)]}
    return request, plan, history


def recorded_execution(target: str | None = None) -> tuple[dict[str, Any], ...]:
    request, plan, history = registered_analysis()
    request["planned_units"] = request["accounting"]["planned"]
    request["target_half_width"] = plan["size"]["target_half_width"] = target
    plan["analysis_rules"]["H1"] = rule_commitment(rule_specification(request))
    digest = plan_digest(plan)
    request["rule"]["plan_digest"] = history["records"][0]["plan_digest"] = digest
    run = {
        "schema_version": "1.0",
        "plan_digest": digest,
        "analysis_digest": digest_object("statistics.analysis", request),
        "observed_at": request["rule"]["observed_at"],
        "interim_looks": 0,
        "stopped_by": "fixed_target",
    }
    return request, plan, history, run


def fixture() -> dict[str, bytes]:
    analysis, plan, history = registered_analysis()
    documents = {
        "difference.json": base(),
        "clustered.json": clustered(),
        "enumerated.json": enumerated(),
        "missing-trials.json": missing_trials(),
        "missing-blocks.json": missing_blocks(),
        "constant-clusters.json": constant_clusters(),
        "splits.json": splits(),
        "splits-leaking.json": leaking(),
        "family.json": family(),
        "registered-analysis.json": analysis,
        "registered-plan.json": plan,
        "registered-history.json": history,
        "proposed-rule.json": rule_specification(analysis),
    }
    executed, frozen, timings, receipt = recorded_execution()
    documents.update(
        {
            "execution/analysis.json": executed,
            "execution/plan.json": frozen,
            "execution/history.json": timings,
            "execution/record.json": receipt,
            "execution/outcome-stop.json": receipt | {"interim_looks": 1, "stopped_by": "outcome"},
        }
    )
    documents.update(
        {f"reference/{name}.json": case for name, case in synthetic_cases.fixture_cases().items()}
    )
    return {name: pretty(document).encode() for name, document in documents.items()}


if __name__ == "__main__":
    oc_testing.write_tree(FIXTURE, fixture())
