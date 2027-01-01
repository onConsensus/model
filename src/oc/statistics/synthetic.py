"""Bounded, offline reference calculations over explicitly invented aggregates."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from decimal import ROUND_CEILING, localcontext
from fractions import Fraction
from math import comb
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import Outcome
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.manifest.findings import Findings
from oc.statistics import reference as ref
from oc.statistics.analysis import rounded
from oc.statistics.reasons import StatisticsReason as R


def _probability(value: str, *, interior: bool = False) -> Fraction:
    p = Fraction(value)
    if not 0 <= p <= 1 or (interior and p in (0, 1)):
        raise OcError(R.STATISTICS_DATA_INVALID, "probability outside its permitted range")
    return p


def _mass(trials: int, p: Fraction) -> list[int]:
    """Binomial masses as integer numerators over one common denominator."""
    a, b = p.numerator, p.denominator
    return [comb(trials, k) * a**k * (b - a) ** (trials - k) for k in range(trials + 1)]


def _upper_tail(count: int, trials: int, p: Fraction) -> Fraction:
    return Fraction(sum(_mass(trials, p)[count:]), p.denominator**trials)


def _interval(bounds: ref.Interval) -> dict[str, str | None]:
    return {"low": rounded(bounds.low), "high": rounded(bounds.high)}


def _binomial(case: Mapping[str, Any], f: Findings) -> dict[str, Any]:
    n = case["trials"]
    null = _probability(case["null_probability"])
    alternative = _probability(case["alternative_probability"])
    alpha = _probability(case["alpha"], interior=True)
    confidence = _probability(case["confidence"], interior=True)
    target = _probability(case["target_half_width"], interior=True)
    target_power = _probability(case["target_power"], interior=True)
    if alternative <= null or target >= Fraction(1, 2):
        raise OcError(
            R.STATISTICS_DATA_INVALID, "expected a greater alternative and half width below 1/2"
        )

    # The upper tail is monotone in p, so size at the boundary controls H0: p <= p0.
    cutoff, accumulated = n + 1, 0
    denominator = null.denominator**n
    for count, integer_mass in reversed(list(enumerate(_mass(n, null)))):
        proposed = accumulated + integer_mass
        if Fraction(proposed, denominator) > alpha:
            break
        cutoff, accumulated = count, proposed

    size = Fraction(accumulated, denominator)
    power = _upper_tail(cutoff, n, alternative)
    with localcontext(prec=ref.PRECISION):
        z = ref.normal_quantile(ref.decimal(confidence))
        half_width = z / (2 * (n + z * z).sqrt())
        required = z * z * (ref.decimal(1 / (4 * target * target)) - 1)
        required_n = max(1, int(required.to_integral_value(rounding=ROUND_CEILING)))

    f.ok("calculation")
    return {
        "independent_trials": n,
        "null_sampling_mean": str(n * null),
        "null_sampling_variance": str(n * null * (1 - null)),
        "alternative_risk_difference": str(alternative - null),
        "rejection_at_or_above": cutoff if cutoff <= n else None,
        "size_exact": str(size),
        "power_exact": str(power),
        "power_target_met": power >= target_power,
        "confidence": case["confidence"],
        "worst_wilson_half_width": rounded(half_width),
        "precision_target_met": n >= required_n,
        "trials_for_worst_case_precision": str(required_n),
    }


def _bayes(case: Mapping[str, Any], f: Findings) -> dict[str, Any]:
    n, events = case["trials"], case["successes"]
    if events > n:
        raise OcError(R.STATISTICS_DENOMINATOR_MISMATCH, "successes exceed the observed trials")
    mass = _probability(case["credible_mass"], interior=True)
    threshold = _probability(case["exceeds"])
    a, b = case["prior_alpha"] + events, case["prior_beta"] + n - events
    mean = Fraction(a, a + b)
    variance = Fraction(a * b, (a + b) ** 2 * (a + b + 1))
    # For positive integer beta shapes, this binomial identity also gives the
    # posterior tail at an exact rational threshold.
    exceedance = 1 - _upper_tail(a, a + b - 1, threshold)
    f.ok("calculation")
    return {
        "posterior_alpha": a,
        "posterior_beta": b,
        "prior_only": n == 0,
        "mean_exact": str(mean),
        "variance_exact": str(variance),
        "predictive_one_success_exact": str(mean),
        "exceeds_exact": str(exceedance),
        "equal_tailed_credible_interval": _interval(ref.beta_interval(a, b, ref.decimal(mass))),
        "credible_mass": case["credible_mass"],
    }


def _arm_counts(arm: Mapping[str, Any]) -> tuple[int, int]:
    events, total = int(arm["events"]), int(arm["total"])
    if events > total:
        raise OcError(R.STATISTICS_DENOMINATOR_MISMATCH, "events exceed the observed total")
    return events, total


def _effect(case: Mapping[str, Any], f: Findings) -> dict[str, Any]:
    level = ref.decimal(_probability(case["confidence"], interior=True))
    first, second = (_arm_counts(case[group]) for group in ("baseline", "comparison"))
    a, b = Fraction(*first), Fraction(*second)
    difference, interval = ref.newcombe(first, second, level)
    risk_ratio = b / a if a else None
    odds_ratio = b * (1 - a) / (a * (1 - b)) if a and b < 1 and a < 1 else None
    f.ok("calculation")
    return {
        "baseline_risk_exact": str(a),
        "comparison_risk_exact": str(b),
        "risk_difference_exact": str(difference),
        "risk_difference_newcombe_interval": _interval(interval),
        "confidence": case["confidence"],
        "risk_ratio_exact": None if risk_ratio is None else str(risk_ratio),
        "odds_ratio_exact": None if odds_ratio is None else str(odds_ratio),
    }


def _sensitivity_arm(arm: Mapping[str, Any]) -> tuple[Fraction, Fraction, Fraction]:
    events, n = _arm_counts(arm)
    m = arm["missing"]
    low, high = Fraction(arm["delta_low"]), Fraction(arm["delta_high"])
    if not -1 <= low <= high <= 1:
        raise OcError(R.STATISTICS_BOUNDS_INVALID, "expected ordered risk shifts within [-1, 1]")
    p = Fraction(events, n)
    left, right = max(Fraction(0), p + low), min(Fraction(1), p + high)
    if m and left > right:
        raise OcError(
            R.STATISTICS_BOUNDS_INVALID, "risk shift has no feasible missing outcome risk"
        )
    return p, (events + m * left) / (n + m), (events + m * right) / (n + m)


def _sensitivity(case: Mapping[str, Any], f: Findings) -> dict[str, Any]:
    a, a_low, a_high = _sensitivity_arm(case["baseline"])
    b, b_low, b_high = _sensitivity_arm(case["comparison"])
    low, high = b_low - a_high, b_high - a_low
    threshold = Fraction(case["threshold"])
    if not -1 <= threshold <= 1:
        raise OcError(
            R.STATISTICS_BOUNDS_INVALID, "a risk difference threshold lies within [-1, 1]"
        )
    position = "ABOVE" if low > threshold else "BELOW" if high < threshold else "UNRESOLVED"
    f.ok("calculation")
    return {
        "observed_difference_exact": str(b - a),
        "adjusted_difference_low_exact": str(low),
        "adjusted_difference_high_exact": str(high),
        "threshold_position": position,
        "null_or_threshold_in_range": low <= threshold <= high,
    }


def _weighted(effects: list[Fraction], weights: list[Fraction]) -> Fraction:
    return sum((w * x for w, x in zip(weights, effects, strict=True)), Fraction()) / sum(weights)


def _meta(case: Mapping[str, Any], f: Findings) -> dict[str, Any]:
    studies, method = case["studies"], case["method"]
    confidence = ref.decimal(_probability(case["confidence"], interior=True))
    if len({row["study_id"] for row in studies}) != len(studies):
        raise OcError(R.STATISTICS_DATA_INVALID, "study identifiers must be distinct")
    assumptions = case["assumptions"]
    needed = ["independent", "compatible_estimands", "comparable_populations"]
    if method == "random_effects":
        needed.append("exchangeable_effects")
    k = len(studies)
    for key in needed:
        if assumptions[key] == "violated":
            f.fail("pooling", R.STATISTICS_IDENTIFICATION_UNRESOLVED, key)
        elif assumptions[key] == "unknown":
            f.unknown("pooling", R.STATISTICS_IDENTIFICATION_UNRESOLVED, key)
    f.settle("pooling")
    effects = [Fraction(row["estimate"]) for row in studies]
    variances = [Fraction(row["variance"]) for row in studies]
    if any(v <= 0 for v in variances):
        raise OcError(R.STATISTICS_DATA_INVALID, "within-study variances must be positive")
    fields = {
        "studies": k,
        "estimand": case["estimand"],
        "unit": case["unit"],
        "population": case["population"],
        "assumptions": dict(assumptions),
    }
    if f.verdict is not Outcome.PASS:
        return fields

    weights = [1 / v for v in variances]
    total = sum(weights, Fraction())
    common = _weighted(effects, weights)
    q = sum((w * (x - common) ** 2 for w, x in zip(weights, effects, strict=True)), Fraction())
    excess = max(Fraction(), q - (k - 1))
    tau2 = excess / (total - sum((w * w for w in weights), Fraction()) / total)
    if method == "random_effects":
        weights = [Fraction(1) / (variance + tau2) for variance in variances]
    pooled = _weighted(effects, weights)
    variance = 1 / sum(weights, Fraction())
    with localcontext(prec=ref.PRECISION):
        middle = ref.decimal(pooled)
        half = ref.normal_quantile(confidence) * ref.decimal(variance).sqrt()
        interval = ref.Interval(middle - half, middle + half)
    return fields | {
        "estimate_exact": str(pooled),
        "model_variance_exact": str(variance),
        "interval_normal_approximation": _interval(interval),
        "confidence": case["confidence"],
        "q_exact": str(q),
        "heterogeneity_df": k - 1,
        "i_squared_exact": str(excess / q) if q else "0",
        "tau_squared_dl_exact": str(tau2),
    }


type Calculation = tuple[
    Callable[[Mapping[str, Any], Findings], dict[str, Any]], str, tuple[str, ...]
]

NUMERICAL: dict[str, Calculation] = {
    "binomial": (
        _binomial,
        "Prospective upper-tail test with independent, common-probability Bernoulli trials.",
        (
            "Power is conditional on the stated alternative and fixed sample size.",
            "Precision is the continuous worst-case Wilson score half width.",
        ),
    ),
    "bayes": (
        _bayes,
        "Conjugate beta prior and independent common-probability Bernoulli observations.",
        (
            "The credible interval is conditional on the prior and likelihood.",
            "With zero trials the posterior equals the prior.",
        ),
    ),
    "effect": (
        _effect,
        "Binary outcomes in independent synthetic arms, comparison minus baseline.",
        (
            "The interval is for the risk difference only.",
            "Boundary ratio estimates are unavailable where the odds or denominator are undefined.",
            "The contrast describes an association unless the design identifies a causal effect.",
        ),
    ),
    "sensitivity": (
        _sensitivity,
        "Pattern-mixture sensitivity using synthetic binary response and nonresponse totals.",
        (
            "Missing risks vary over the feasible part of the supplied shift bounds.",
            "The resulting range is conditional on those bounds and omits sampling uncertainty.",
        ),
    ),
    "meta": (
        _meta,
        "Inverse-variance pooling of synthetic, comparable study effects.",
        (
            "The lineage and independence of the supplied study estimates require review.",
            "The normal interval ignores uncertainty in estimated heterogeneity.",
            "Few studies can yield unstable heterogeneity estimates, including zero.",
        ),
    ),
}


def report(action: str, case: Any, definition: Calculation) -> dict[str, Any]:
    function, scope, limitations = definition
    validate(case, f"v1/statistics/{action}.schema.json")
    findings = Findings()
    results = function(case, findings)
    body = {
        "schema_version": "1.0",
        "synthetic": True,
        "case_id": case["case_id"],
        "input_digest": digest_object(f"statistics.{action}", case),
        "calculation": action,
        "scope": scope,
        "limitations": list(limitations),
        "findings": findings.to_list(),
        "verdict": findings.verdict.value,
        "results": results,
    }
    validate(body, "v1/statistics/reference_report.schema.json")
    return body
