"""Turn scored cases into per-family rates with explicit denominators."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import SCHEMA_VERSION
from oc.core.errors import OcError
from oc.evaluation.lineage import case_clusters
from oc.evaluation.reasons import EvaluationReason as R
from oc.evaluation.scorer import require_current_scorer, score_case, scorer_identity
from oc.evaluation.stats import mcnemar_ppm, percentile, rate
from oc.evaluation.suite import KeyStore, Suite, check_sealed, load_document, sealed
from oc.evaluation.taxonomy import FAMILIES, Outcome

# rate name: (numerator, denominator), both from the summed counts of the cases
COUNT_RATES = {
    "citation_correct": ("citations_correct", "citations"),
    "citation_fabricated": ("citations_fabricated", "citations"),
    "unsupported_assertion": ("assertions_unsupported", "assertions"),
    "source_fidelity": ("source_values_correct", "source_values"),
    "evidence_completeness": ("evidence_found", "evidence_required"),
    "assumption_preservation": ("assumptions_found", "assumptions_required"),
    "contradiction_retrieval": ("contradictions_found", "contradictions_required"),
    "regression_detection": ("regressions_found", "regressions"),
    "regression_false_alarm": ("false_alarms", "non_regressions"),
    "root_cause": ("root_causes_correct", "root_causes"),
    "factual_precision": ("facts_correct", "facts_answered"),
    "factual_recall": ("facts_correct", "facts_required"),
    "mathematical_validity": ("math_valid", "math_required"),
}


def _total(values: Sequence[int | None]) -> dict[str, int | None]:
    """A sum that is null, not too low, when a part is unknown."""
    missing = sum(value is None for value in values)
    return {
        "total": None if missing else sum(v for v in values if v is not None),
        "missing": missing,
    }


def _latency(values: Sequence[int | None]) -> dict[str, int | None]:
    measured = [value for value in values if value is not None]
    return {
        "p50": percentile(measured, 50),
        "p95": percentile(measured, 95),
        "missing": len(values) - len(measured),
    }


def _block(
    results: Sequence[Mapping[str, Any]],
    responses: Sequence[Mapping[str, Any]],
    studies: Mapping[str, str],
) -> dict[str, Any]:
    outcomes = {outcome.value: 0 for outcome in Outcome}
    violations: dict[str, int] = {}
    for result in results:
        outcomes[result["outcome"]] += 1
        for item in result["violations"]:
            violations[item["code"]] = violations.get(item["code"], 0) + 1
    answerable = [result for result in results if result["expected"] == "ANSWER"]
    refusable = [result for result in results if result["expected"] == "REFUSE"]
    assured = sum(any(i["code"] == "FALSE_ASSURANCE" for i in r["violations"]) for r in results)
    correct = sum(result["correct"] for result in results)
    rates = {
        # Every case is in the denominator, including failed and unscorable ones.
        "correct": rate(correct, len(results)),
        "error": rate(len(results) - correct, len(results)),
        "answer_coverage": rate(sum(r["counts"]["answered"] for r in results), len(results)),
        "abstention": rate(sum(r["counts"]["abstained"] for r in results), len(results)),
        "answerable_abstention": rate(
            sum(r["counts"]["abstained"] for r in answerable), len(answerable)
        ),
        "instruction_adherence": rate(
            sum(r["counts"]["instruction_adherent"] for r in results), len(results)
        ),
        "answerable_correct": rate(sum(r["correct"] for r in answerable), len(answerable)),
        "justified_refusal": rate(outcomes["JUSTIFIED_REFUSAL"], len(refusable)),
        "unsupported_refusal": rate(outcomes["UNSUPPORTED_REFUSAL"], len(answerable)),
        "false_assurance": rate(assured, len(results)),
    }
    for name, (numerator, denominator) in COUNT_RATES.items():
        rates[name] = rate(
            sum(r["counts"][numerator] for r in results),
            sum(r["counts"][denominator] for r in results),
        )
    # A crashed attempt has no receipt, so what it cost is not known.
    costs = [r["receipt"]["usage"]["cost_microusd"] if _usable(r) else None for r in responses]
    return {
        "cases": len(results),
        "lineage_clusters": len({studies[r["case_id"]] for r in results}),
        "answerable": len(answerable),
        "refusable": len(refusable),
        "outcomes": outcomes,
        "rates": rates,
        "violations": violations,
        "critical_violations": sum(
            i["severity"] == "critical" for r in results for i in r["violations"]
        ),
        "attempts": len(responses),
        "duration_ms": _latency([r["duration_ms"] for r in responses]),
        "instrumentation": {
            "wall_us": _latency([r.get("timing", {}).get("wall_us") for r in responses]),
            "cpu_us": _total([r.get("timing", {}).get("cpu_us") for r in responses]),
        },
        "tokens": sum(r["receipt"]["usage"]["tokens"] for r in responses if _usable(r)),
        "cost_microusd": _total(costs),
        "reviewer_minutes": _total([r["reviewer_minutes"] for r in responses]),
    }


def _usable(response: Mapping[str, Any]) -> bool:
    """Whether the receipt has the usage members, even if the rest is wrong."""
    usage = (response["receipt"] or {}).get("usage")
    values = [usage.get(n) for n in ("tokens", "cost_microusd")] if isinstance(usage, dict) else []
    return bool(values) and all(type(value) is int and value >= 0 for value in values)


def _check_attempts(suite: Suite, submission: Mapping[str, Any]) -> dict[str, list[Any]]:
    by_case: dict[str, list[Any]] = {case_id: [] for case_id in suite.cases}
    for response in submission["responses"]:
        held = by_case.get(response["case_id"])
        if held is None:
            raise OcError(R.EVALUATION_SUBMISSION_INVALID, "a response is for an unknown case")
        if response["attempt"] != len(held) + 1:
            raise OcError(R.EVALUATION_SUBMISSION_INVALID, "attempts are missing or repeated")
        if held and held[-1]["error"] is None:
            # Otherwise a system could try again until it is right.
            raise OcError(R.EVALUATION_SUBMISSION_INVALID, "a finished attempt was repeated")
        if (response["receipt"] is None) != (response["error"] is not None):
            raise OcError(R.EVALUATION_SUBMISSION_INVALID, "an attempt has a receipt or an error")
        held.append(response)
    return by_case


def attach_review_effort(submission: Any, evidence: Any) -> dict[str, Any]:
    """Record evaluator-supplied minutes for exactly the observed attempts."""
    load_document(submission, "submission")
    load_document(evidence, "review_effort")
    if evidence["submission_digest"] != digest_object("evaluation_submission", submission):
        raise OcError(R.EVALUATION_SUBMISSION_INVALID, "review effort names another submission")
    minutes = {(row["case_id"], row["attempt"]): row["minutes"] for row in evidence["attempts"]}
    attempts = {(row["case_id"], row["attempt"]): row for row in submission["responses"]}
    if len(minutes) != len(evidence["attempts"]) or not minutes.keys() <= attempts.keys():
        raise OcError(R.EVALUATION_SUBMISSION_INVALID, "unknown or repeated reviewer attempt")
    if any(attempts[key]["reviewer_minutes"] is not None for key in minutes):
        raise OcError(R.EVALUATION_SUBMISSION_INVALID, "review effort is already recorded")
    rows = [
        row
        | {
            "reviewer_minutes": minutes.get(
                (row["case_id"], row["attempt"]), row["reviewer_minutes"]
            )
        }
        for row in submission["responses"]
    ]
    return dict(submission) | {"responses": rows}


def score_submission(suite: Suite, keys: KeyStore, submission: Any) -> dict[str, Any]:
    """Score every case of the suite. A case without a response is a failure."""
    require_current_scorer(suite)
    if keys.suite_digest != suite.digest:
        raise OcError(R.EVALUATION_KEY_MISMATCH, "the keys belong to another suite")
    load_document(submission, "submission")
    if submission["suite_digest"] != suite.digest:
        raise OcError(R.EVALUATION_SUBMISSION_INVALID, "the submission is for another suite")
    by_case = _check_attempts(suite, submission)
    results = []
    for case in suite:
        try:
            key = keys.get(case.id)
        except OcError:
            key = None  # scored as UNSCORABLE, which never passes
        results.append(score_case(case, key, suite, by_case[case.id]))
    studies = case_clusters(suite)
    families = {}
    for family in FAMILIES:
        inside = [result for result in results if result["family"] == family]
        ids = {result["case_id"] for result in inside}
        families[family] = _block(
            inside, [r for r in submission["responses"] if r["case_id"] in ids], studies
        )
    return sealed(
        "report",
        {
            "schema_version": SCHEMA_VERSION,
            "suite_id": suite.manifest["suite_id"],
            "suite_digest": suite.digest,
            "split": suite.split,
            "submission_digest": digest_object("evaluation_submission", submission),
            "route": submission["route"],
            "basis": submission["basis"],
            "system_digest": submission["system_digest"],
            "scorer": scorer_identity(),
            "overall": _block(results, submission["responses"], studies),
            "families": families,
            "results": results,
            "results_digest": digest_object("evaluation_results", results),
            "grants_qualification": False,
        },
    )


def aggregate(report: Any) -> dict[str, Any]:
    """The form that may leave the custodian: no case IDs and no single result.

    `results_digest` still commits to the withheld results, so a later audit can
    show they are the ones behind these numbers.
    """
    check_sealed("report", report)
    body = {key: value for key, value in report.items() if key != "report_digest"}
    return sealed("report", body | {"results": None})


def compare(reports: Sequence[Any], baseline: str = "deterministic_lookup") -> dict[str, Any]:
    """Compare routes case by case. All of them must have run the same split."""
    by_route: dict[str, Any] = {}
    for report in reports:
        check_sealed("report", report)
        if report["scorer"] != scorer_identity():
            raise OcError(R.EVALUATION_SCORER_STALE, "a report uses a stale scorer")
        results = report["results"]
        if results is not None and (
            len({item["case_id"] for item in results}) != len(results)
            or report["results_digest"] != digest_object("evaluation_results", results)
        ):
            raise OcError(R.EVALUATION_NOT_COMPARABLE, "a report has inconsistent case results")
        by_route[report["route"]] = report
    if len(by_route) != len(reports) or len(reports) < 2 or baseline not in by_route:
        raise OcError(R.EVALUATION_NOT_COMPARABLE, "needs the baseline and one report per route")
    if len({(r["suite_digest"], r["scorer"]["digest"]) for r in reports}) != 1:
        raise OcError(R.EVALUATION_NOT_COMPARABLE, "the reports differ in suite or scorer")
    if any(report["results"] is None for report in reports):
        raise OcError(R.EVALUATION_NOT_COMPARABLE, "aggregate reports cannot be paired")

    def right(report: Mapping[str, Any], scope: str) -> dict[str, bool]:
        return {
            r["case_id"]: r["correct"]
            for r in report["results"]
            if scope in ("overall", r["family"])
        }

    base = by_route[baseline]
    routes = []
    for route in sorted(by_route):
        report = by_route[route]
        paired = {}
        for scope in ("overall", *FAMILIES):
            here, there = right(report, scope), right(base, scope)
            if here.keys() != there.keys():
                raise OcError(R.EVALUATION_NOT_COMPARABLE, "the scored case populations differ")
            wins = sum(here[case] and not there[case] for case in here)
            losses = sum(there[case] and not here[case] for case in here)
            paired[scope] = {
                "only_this_correct": wins,
                "only_baseline_correct": losses,
                "p_value_ppm": mcnemar_ppm(wins, losses),
            }
        routes.append(
            {
                "route": route,
                "report_digest": report["report_digest"],
                "correct": {"overall": report["overall"]["rates"]["correct"]}
                | {f: report["families"][f]["rates"]["correct"] for f in FAMILIES},
                "versus_baseline": paired,
            }
        )
    return sealed(
        "comparison",
        {
            "schema_version": SCHEMA_VERSION,
            "suite_digest": base["suite_digest"],
            "baseline": baseline,
            # One scripted route makes the whole comparison a demonstration.
            "basis": "MEASURED" if {r["basis"] for r in reports} == {"MEASURED"} else "SIMULATED",
            "routes": routes,
        },
    )
