"""Reproduce the fixed public comparison without a model or private keys."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from oc.core.canonical import load_file
from oc.core.contracts import SCHEMA_VERSION
from oc.core.errors import OcError
from oc.evaluation.criteria import assess, load_criteria
from oc.evaluation.harness import run
from oc.evaluation.mock import responder
from oc.evaluation.reasons import EvaluationReason as R
from oc.evaluation.report import aggregate, compare, score_submission
from oc.evaluation.scorer import require_current_scorer
from oc.evaluation.suite import KeyStore, Suite, composition, load_document, sealed
from oc.evaluation.taxonomy import FAMILIES

ROUTES = ("deterministic_lookup", "model_only", "grounded", "always_abstain")


def benchmark(root: Path, *, measure: bool = False) -> dict[str, Any]:
    """Run the same cases against the three public routes and an abstention control."""
    suite = Suite.load(root, public_30=True)
    require_current_scorer(suite)
    keys = KeyStore(root / "keys", suite)
    mix = composition(suite, keys)
    if any(not 0 < counts["refusals"] < counts["cases"] for counts in mix.values()):
        raise OcError(
            R.EVALUATION_SUITE_INVALID, "the public cohort needs both decisions per family"
        )
    reports = [
        score_submission(suite, keys, run(suite, responder(route, suite, keys), measure=measure))
        for route in ROUTES
    ]
    criteria = load_criteria("development")
    return sealed(
        "benchmark",
        {
            "schema_version": SCHEMA_VERSION,
            "suite_digest": suite.digest,
            "basis": "SIMULATED",
            "cases_by_family": mix,
            "timing_measured": measure,
            "comparison": compare(reports),
            "routes": [
                {"report": aggregate(report), "assessment": assess(aggregate(report), criteria)}
                for report in reports
            ],
            "grants_qualification": False,
        },
    )


def qualification_plan() -> dict[str, Any]:
    """The public specification. It contains no cases or answers."""
    document = load_document(
        load_file(Path(__file__).with_name("qualification_plan.json")), "qualification_plan"
    )
    if {item["family"] for item in document["families"]} != FAMILIES.keys():
        raise OcError(R.EVALUATION_SUITE_INVALID, "the qualification plan must cover every family")
    return dict(document)
