"""Hand-checkable benchmark inputs. Every aggregate and study is invented."""

from __future__ import annotations

from typing import Any

import oc_testing

FIXTURES = oc_testing.FIXTURES / "statistics" / "reference"


def _example(case_id: str, **fields: Any) -> dict[str, Any]:
    return {"schema_version": "1.0", "synthetic": True, "case_id": case_id, **fields}


def binomial() -> dict[str, Any]:
    # The only rejecting event is four successes. Its size is (1/2)^4.
    return _example(
        "four-draws",
        trials=4,
        null_probability="0.5",
        alternative_probability="0.75",
        alpha="0.1",
        confidence="0.95",
        target_half_width="0.2",
        target_power="0.8",
    )


def bayes() -> dict[str, Any]:
    # A uniform prior and one success give density 2p, with CDF p squared.
    return _example(
        "one-success",
        trials=1,
        successes=1,
        prior_alpha=1,
        prior_beta=1,
        credible_mass="0.95",
        exceeds="0.5",
    )


def effect() -> dict[str, Any]:
    return _example(
        "binary-effects",
        baseline={"events": 48, "total": 80},
        comparison={"events": 56, "total": 70},
        confidence="0.95",
    )


def sensitivity() -> dict[str, Any]:
    # Each arm is half observed. The missing risks can each range from zero to one.
    return _example(
        "half-unobserved",
        baseline={
            "events": 3,
            "total": 10,
            "missing": 10,
            "delta_low": "-0.3",
            "delta_high": "0.7",
        },
        comparison={
            "events": 7,
            "total": 10,
            "missing": 10,
            "delta_low": "-0.7",
            "delta_high": "0.3",
        },
        threshold="0",
    )


def meta() -> dict[str, Any]:
    # Common weights 4 and 4 give Q=8. DL tau squared=(8-1)/(8-32/8)=7/4.
    return _example(
        "two-study-synthesis",
        method="random_effects",
        confidence="0.95",
        estimand="difference in time",
        unit="minutes",
        population="invented workflows",
        assumptions=dict.fromkeys(
            (
                "independent",
                "compatible_estimands",
                "comparable_populations",
                "exchangeable_effects",
            ),
            "asserted",
        ),
        studies=[
            {"study_id": "one", "estimate": "0", "variance": "0.25"},
            {"study_id": "two", "estimate": "2", "variance": "0.25"},
        ],
    )


def identify() -> dict[str, Any]:
    return _example(
        "measured-common-cause",
        nodes=[{"id": name, "observed": True} for name in ("treat", "result", "cause")],
        edges=[
            {"source": a, "target": b}
            for a, b in (("cause", "treat"), ("cause", "result"), ("treat", "result"))
        ],
        treatment="treat",
        outcome="result",
        adjust=["cause"],
        target_population="invented workflows",
        assumptions={
            "consistency": "asserted",
            "positivity": "asserted",
            "graph_adequacy": "asserted",
            "selection": "absent",
        },
    )


def fixture_cases() -> dict[str, dict[str, Any]]:
    return {
        "binomial": binomial(),
        "bayes": bayes(),
        "effect": effect(),
        "sensitivity": sensitivity(),
        "meta": meta(),
        "identify": identify(),
        "unadjusted": identify() | {"case_id": "unblocked-common-cause", "adjust": []},
    }
