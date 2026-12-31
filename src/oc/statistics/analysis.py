"""What aggregated counts support, and how a registered rule comes out.

Two questions are kept apart. The verdict says whether the analysis is sound.
The outcome says what a sound analysis found, and REFUTED or INCONCLUSIVE is as
much a finding as SUPPORTED. An analysis that is not sound has no outcome.
"""

from __future__ import annotations

import operator
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from fractions import Fraction
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import Outcome
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.manifest.findings import Findings
from oc.statistics import reference as ref
from oc.statistics.reasons import StatisticsReason as R
from oc.statistics.registration import check_registration, rule_commitment, rule_specification

ANALYSIS = "v1/statistics/analysis.schema.json"
ASSESSMENT = "v1/statistics/assessment.schema.json"
FEW_CLUSTERS = 10
MAX_MISSING = 5_000  # beyond this the ways to divide missing units are not listed
_PLACES = Decimal("0.000001")
_RELATIONS = {
    "gt": operator.gt,
    "ge": operator.ge,
    "lt": operator.lt,
    "le": operator.le,
    "eq": operator.eq,
}


@dataclass(frozen=True, slots=True)
class Estimate:
    value: Fraction
    analysed: int
    independent: int
    interval: ref.Interval | None = None
    method: str | None = None
    p_value: Fraction | None = None
    design_effect: Fraction | None = None


def rounded(value: Fraction | Decimal | None) -> str | None:
    """Six decimals for reading. Decisions use the unrounded value."""
    if value is None:
        return None
    number = ref.decimal(value) if isinstance(value, Fraction) else value
    with localcontext(prec=ref.PRECISION):
        number = number.quantize(_PLACES, ROUND_HALF_EVEN)
    return format(number if number else abs(number), "f")


def _analysed(data: Mapping[str, Any]) -> int:
    if data["kind"] == "paired_difference":
        return sum(data["pairs"].values())
    if data["kind"] == "mean":
        return len(data["blocks"])
    return sum(arm["total"] for arm in data["arms"])


def _shape(data: Mapping[str, Any]) -> None:
    """Exactly the members that the kind of estimate needs."""
    arms = {"proportion": 1, "difference": 2}.get(data["kind"], 0)
    if (
        len(data["arms"]) != arms
        or (data["pairs"] is not None) != (data["kind"] == "paired_difference")
        or (data["blocks"] is not None) != (data["kind"] == "mean")
    ):
        raise OcError(R.STATISTICS_DATA_INVALID, "the data do not fit the kind of estimate")


def _counts(request: Mapping[str, Any], f: Findings) -> int:
    accounting, data = request["accounting"], request["data"]
    analysed = _analysed(data)
    excluded: int = sum(item["count"] for item in accounting["excluded"])
    known = analysed + excluded + accounting["missing"] + accounting["no_response"]
    if known != accounting["planned"]:
        f.fail(
            "denominators", R.STATISTICS_DENOMINATOR_MISMATCH, f"{known} of {accounting['planned']}"
        )
    for arm in data["arms"]:
        clusters = arm["clusters"]
        if arm["events"] > arm["total"] or (
            clusters is not None
            and (
                sum(c["total"] for c in clusters) != arm["total"]
                or sum(c["events"] for c in clusters) != arm["events"]
                or any(c["events"] > c["total"] for c in clusters)
            )
        ):
            f.fail("denominators", R.STATISTICS_DENOMINATOR_MISMATCH, arm["name"])
        if arm["total"] == 0:
            f.fail("responses", R.STATISTICS_ZERO_RESPONSES, arm["name"])
    if request["unit_of_analysis"]["clustered_by"] is None and any(
        arm["clusters"] is not None for arm in data["arms"]
    ):
        f.fail("dependence", R.STATISTICS_DEPENDENCE_IGNORED, "clustered_by")
    if data["kind"] == "mean" and data["bounds"] is not None:
        low, high = (Fraction(data["bounds"][side]) for side in ("low", "high"))
        if low > high or any(not low <= Fraction(value) <= high for value in data["blocks"]):
            f.fail("bounds", R.STATISTICS_BOUNDS_INVALID, "blocks")
    if analysed == 0:
        f.fail("responses", R.STATISTICS_ZERO_RESPONSES, "all")
    by_arm = request["missing_arms"]
    if by_arm is not None and (
        len(by_arm) != len(data["arms"]) or sum(by_arm) != accounting["missing"]
    ):
        f.fail("denominators", R.STATISTICS_DENOMINATOR_MISMATCH, "missing_arms")
    for item in accounting["excluded"]:
        if item["depends_on_outcome"] and item["count"]:
            f.fail("selection", R.STATISTICS_SELECTION_BIAS, item["reason"])
    f.settle("denominators")
    f.settle("responses")
    return excluded


def _domain(request: Mapping[str, Any], f: Findings) -> bool:
    """Whether the claim stays within what was observed. True if it generalizes."""
    claim, observed = request["claim"], request["observed"]
    selection, source = observed["selection"], request["error_source"]
    generalizes = bool(claim["population"] != observed["population"])
    if generalizes:
        # Only a random or complete selection speaks for its frame, and only for that.
        if claim["population"] != observed["frame"] or source != "sampling":
            f.fail("population", R.STATISTICS_OUT_OF_DOMAIN, claim["population"])
        elif selection == "convenience":
            f.fail("selection", R.STATISTICS_SELECTION_BIAS, selection)
        elif selection in ("self_selected", "unknown"):
            f.unknown("selection", R.STATISTICS_SELECTION_UNSETTLED, selection)
        if request["accounting"]["no_response"]:
            # Those who did not answer may differ from those who did.
            f.unknown("selection", R.STATISTICS_SELECTION_UNSETTLED, "no_response")
    elif request["accounting"]["no_response"]:
        f.unknown("selection", R.STATISTICS_SELECTION_UNSETTLED, "no_response", required=False)
    if claim["horizon"] is not None and (
        observed["horizon"] is None or claim["horizon"] > observed["horizon"]
    ):
        f.fail("horizon", R.STATISTICS_OUT_OF_DOMAIN, "horizon")
    if claim["kind"] == "causal" and (
        request["allocation"] == "observational" or request["confounders"]
    ):
        f.fail("causation", R.STATISTICS_CAUSAL_UNSUPPORTED, request["allocation"])
    elif request["confounders"]:
        for name in request["confounders"]:
            f.unknown("causation", R.STATISTICS_CONFOUNDED, name, required=False)
    for check in ("population", "selection", "horizon", "causation"):
        f.settle(check)
    return generalizes


def _pairs(data: Mapping[str, Any]) -> tuple[int, int, int]:
    pairs = data["pairs"]
    return pairs["only_first"], pairs["only_second"], sum(pairs.values())


def _exact(data: Mapping[str, Any]) -> Fraction:
    """The value itself, without any uncertainty."""
    if data["kind"] == "mean":
        blocks = [Fraction(value) for value in data["blocks"]]
        return sum(blocks, Fraction(0)) / len(blocks)
    if data["kind"] == "paired_difference":
        first, second, total = _pairs(data)
        return Fraction(second - first, total)
    shares = [Fraction(arm["events"], arm["total"]) for arm in data["arms"]]
    return shares[0] if len(shares) == 1 else shares[1] - shares[0]


def _estimate(
    request: Mapping[str, Any], data: Mapping[str, Any], level: Decimal | None
) -> Estimate:
    kind = data["kind"]
    analysed, cluster = _analysed(data), request["unit_of_analysis"]["clustered_by"]
    if request["error_source"] == "enumeration":
        # Every case was seen. An interval would claim a doubt that does not exist.
        return Estimate(_exact(data), analysed, analysed)
    if level is None:
        raise OcError(R.STATISTICS_METHOD_UNAVAILABLE, "an estimate needs a confidence level")
    if kind == "mean":
        blocks = [Fraction(value) for value in data["blocks"]]
        value, interval = ref.block_mean(blocks, level)
        method = "t interval over independent blocks"
        return Estimate(value, analysed, len(blocks), interval, method)
    if cluster is not None:
        clusters = data["arms"][0]["clusters"] if kind == "proportion" else None
        if clusters is None:
            raise OcError(R.STATISTICS_DEPENDENCE_IGNORED, "rows are clustered, the data are not")
        value, interval, effect = ref.clustered_proportion(
            [(c["events"], c["total"]) for c in clusters], level
        )
        method = "ratio estimate over clusters"
        return Estimate(value, analysed, len(clusters), interval, method, None, effect)
    if kind == "proportion":
        arm = data["arms"][0]
        interval = ref.wilson(arm["events"], arm["total"], level)
        return Estimate(_exact(data), analysed, analysed, interval, "Wilson score")
    if kind == "difference":
        first, second = ((arm["events"], arm["total"]) for arm in data["arms"])
        value, interval = ref.newcombe(first, second, level)
        return Estimate(value, analysed, analysed, interval, "Newcombe hybrid score")
    only_first, only_second, total = _pairs(data)
    value, interval = ref.paired_difference(only_first, only_second, total, level)
    # A p-value from the complete pairs alone would present a selection as a test.
    exact = None if request["accounting"]["missing"] else ref.mcnemar(only_first, only_second)
    return Estimate(value, total, total, interval, "Bonett-Price adjusted Wald", exact)


def _completions(request: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    """The data as they would be if every missing unit had an extreme value.

    Manski's bounds (Am. Econ. Rev. 80, 1990). They need no assumption about why
    units are missing. None if the extremes cannot be listed.
    """
    data, missing = request["data"], request["accounting"]["missing"]
    if missing == 0:
        return [data]
    if missing > MAX_MISSING:
        return None
    if data["kind"] == "mean":
        if data["bounds"] is None:
            return None
        ends = (data["bounds"]["low"], data["bounds"]["high"])
        return [data | {"blocks": data["blocks"] + [end] * missing} for end in ends]
    if data["kind"] == "paired_difference":
        pairs = data["pairs"]
        completions = []
        # At a fixed difference of discordant counts, the adjusted Wald
        # half-width is largest at the greatest possible discordance.
        for change in range(-missing, missing + 1):
            discordant = missing - (missing - change) % 2
            first = (discordant - change) // 2
            second = (discordant + change) // 2
            completions.append(
                data
                | {
                    "pairs": pairs
                    | {
                        "only_first": pairs["only_first"] + first,
                        "only_second": pairs["only_second"] + second,
                        "neither": pairs["neither"] + missing - discordant,
                    }
                }
            )
        return completions
    if request["unit_of_analysis"]["clustered_by"] is not None:
        return None  # which cluster a missing unit belongs to is not known

    def arm(index: int, units: int, events: int) -> dict[str, Any]:
        found: dict[str, Any] = data["arms"][index]
        return found | {"total": found["total"] + units, "events": found["events"] + events}

    if len(data["arms"]) == 1:
        return [data | {"arms": [arm(0, missing, events)]} for events in (0, missing)]
    stated = request["missing_arms"]
    splits = [stated[0]] if stated is not None else range(missing + 1)
    # `x` missing units belong to the first arm and the rest to the second.
    return [
        data | {"arms": [arm(0, x, first), arm(1, missing - x, second)]}
        for x in splits
        for first, second in ((x, 0), (0, missing - x))
    ]


def _holds(side: Mapping[str, Any], low: Decimal | Fraction, high: Decimal | Fraction) -> bool:
    """Whether every value from low to high meets the condition."""
    relation = _RELATIONS[side["relation"]]
    limit = Fraction(side["threshold"])
    return bool(relation(Fraction(low), limit) and relation(Fraction(high), limit))


def _rule(request: Mapping[str, Any], f: Findings) -> None:
    rule = request["rule"]
    if rule is None:
        f.unknown("rule", R.STATISTICS_RULE_NOT_FROZEN, "rule")
        return
    if rule["unit"] != request["unit"]:
        f.fail("rule", R.STATISTICS_UNIT_MISMATCH, rule["unit"])
    if _overlap(rule["supported_if"], rule["refuted_if"]):
        f.fail("rule", R.STATISTICS_RULE_INVALID, rule["id"])
    if rule["plan_digest"] is None or rule["frozen_at"] is None:
        f.unknown("rule", R.STATISTICS_RULE_NOT_FROZEN, rule["id"])
    elif rule["frozen_at"] >= rule["observed_at"]:
        f.fail("rule", R.STATISTICS_RULE_AFTER_RESULT, rule["id"])
    f.settle("rule")


def _overlap(one: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    """Whether one value could support and refute the claim at once."""
    a, b = Fraction(one["threshold"]), Fraction(other["threshold"])
    points = (a, b, (a + b) / 2, min(a, b) - 1, max(a, b) + 1)
    return any(_holds(one, x, x) and _holds(other, x, x) for x in points)


def _supports(side: Mapping[str, Any], found: Estimate) -> bool:
    if found.interval is None:
        return found.method is None and _holds(side, found.value, found.value)
    return _holds(side, found.interval.low, found.interval.high)


def _decide(
    request: Mapping[str, Any],
    found: Estimate,
    completions: list[dict[str, Any]] | None,
    level: Decimal | None,
    block_sensitivity: ref.Interval | None,
    f: Findings,
) -> str:
    rule = request["rule"]
    for outcome, side in (("SUPPORTED", rule["supported_if"]), ("REFUTED", rule["refuted_if"])):
        if not _supports(side, found):
            continue
        if completions is None:
            f.unknown(
                "missingness", R.STATISTICS_MISSING_UNBOUNDED, outcome.lower(), required=False
            )
            return "INCONCLUSIVE"
        # The outcome must survive every way the missing units could have turned out.
        if (
            request["data"]["kind"] == "mean"
            and level is not None
            and request["accounting"]["missing"]
        ):
            survives = block_sensitivity is not None and _holds(
                side, block_sensitivity.low, block_sensitivity.high
            )
        else:
            survives = all(_supports(side, _estimate(request, data, level)) for data in completions)
        if survives:
            return outcome
        f.unknown("missingness", R.STATISTICS_MISSING_DECIDES, outcome.lower(), required=False)
        return "INCONCLUSIVE"
    return "INCONCLUSIVE"


def assess(
    request: Any,
    *,
    plan: Mapping[str, Any] | None = None,
    registrations: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Check an analysis, estimate its effect and apply the registered rule."""
    validate(request, ANALYSIS)
    data, family, source = request["data"], request["family"], request["error_source"]
    _shape(data)
    f = Findings()
    excluded = _counts(request, f)
    generalizes = _domain(request, f)
    _rule(request, f)
    commitment = None
    if plan is not None:
        if request["rule"] is not None:
            commitment = rule_commitment(rule_specification(request))
        check_registration(request, plan, registrations, commitment, f)
    countable = not any(
        i.check in ("denominators", "responses", "dependence", "bounds")
        and i.outcome is Outcome.FAIL
        for i in f.items
    )

    confidence = None if source == "enumeration" else request["confidence"]
    level = Decimal(confidence) if confidence is not None else None
    if family["size"] > 1 and source != "enumeration":
        if family["correction"] == "none":
            f.fail("multiplicity", R.STATISTICS_MULTIPLICITY, f"{family['size']} comparisons")
        elif level is not None:
            with localcontext(prec=ref.PRECISION):
                level = 1 - (1 - level) / family["size"]
    f.settle("multiplicity")

    found, completions, worst, block_sensitivity = None, None, None, None
    if countable:
        completions = _completions(request)
        if completions is not None:
            values = [_exact(completion) for completion in completions]
            worst = min(values), max(values)
        try:
            found = _estimate(request, data, level)
        except OcError as error:
            f.refused("method", error, data["kind"])
        else:
            if found.method is not None and found.interval is None:
                f.unknown("method", R.STATISTICS_VARIANCE_UNRESOLVED, data["kind"], required=False)
            else:
                f.ok("method")
            missing = request["accounting"]["missing"]
            if data["kind"] == "mean" and level is not None and missing and completions is not None:
                low, high = (Fraction(data["bounds"][side]) for side in ("low", "high"))
                block_sensitivity = ref.block_completion_interval(
                    [Fraction(value) for value in data["blocks"]], missing, low, high, level
                )
            few = found.independent < FEW_CLUSTERS
            if few and (data["kind"] == "mean" or found.independent < found.analysed):
                count = str(found.independent)
                f.unknown("dependence", R.STATISTICS_FEW_CLUSTERS, count, required=False)
    half = None
    if found is not None and found.interval is not None:
        with localcontext(prec=ref.PRECISION):
            half = (found.interval.high - found.interval.low) / 2
        target = request["target_half_width"]
        if target is not None and half > Decimal(target):
            f.unknown("precision", R.STATISTICS_PRECISION_MISSED, "half_width", required=False)

    rule = request["rule"]
    outcome = "NOT_EVALUABLE"
    if found is not None and rule is not None and f.verdict is Outcome.PASS:
        outcome = _decide(request, found, completions, level, block_sensitivity, f)
    interval = found.interval if found else None
    body = {
        "schema_version": "1.0",
        "study": request["study"],
        "metric": request["metric"],
        "unit": request["unit"],
        "analysis_digest": digest_object("statistics.analysis", request),
        "estimate": {
            "kind": data["kind"],
            "exact": str(found.value),
            "value": rounded(found.value),
            "analysed": found.analysed,
            "independent_units": found.independent,
        }
        if found
        else None,
        "uncertainty": {
            "source": source,
            "method": found.method if found else None,
            "confidence": confidence,
            "per_comparison": rounded(level),
            "interval": {"low": rounded(interval.low), "high": rounded(interval.high)}
            if interval
            else None,
            "half_width": rounded(half),
            "p_value": rounded(found.p_value) if found else None,
            "design_effect": rounded(found.design_effect) if found else None,
        },
        "missingness": {
            "missing": request["accounting"]["missing"],
            "no_response": request["accounting"]["no_response"],
            "excluded": excluded,
            "worst_case": {"low": rounded(worst[0]), "high": rounded(worst[1])} if worst else None,
        },
        "outcome": outcome,
        "plan_digest": rule["plan_digest"] if rule else None,
        "rule_id": rule["id"] if rule else None,
        "scope": {
            "population": request["claim"]["population"]
            if f.verdict is Outcome.PASS
            else request["observed"]["population"],
            "claim": request["claim"]["kind"],
            "generalizes": generalizes and f.verdict is Outcome.PASS,
        },
        "findings": f.to_list(),
        "verdict": f.verdict.value,
    }
    if block_sensitivity is not None:
        body["missingness"]["block_interval_envelope"] = {
            "low": rounded(block_sensitivity.low),
            "high": rounded(block_sensitivity.high),
        }
    if commitment is not None:
        body["rule_commitment"] = commitment
    result = body | {"assessment_digest": digest_object("statistics.assessment", body)}
    validate(result, ASSESSMENT)
    return result


def family_report(request: Any) -> dict[str, Any]:
    """Adjust a family of p-values. A test without a result counts as p = 1."""
    validate(request, "v1/statistics/family.schema.json")
    f, tests = Findings(), request["tests"]
    names = {test["name"] for test in tests}
    if len(names) != len(tests) or len(tests) != request["planned"]:
        f.fail("family", R.STATISTICS_DENOMINATOR_MISMATCH, f"{len(names)} tests")
    if request["correction"] == "none" and request["planned"] > 1:
        f.fail("multiplicity", R.STATISTICS_MULTIPLICITY, f"{request['planned']} tests")
    p_values = []
    for test in tests:
        if test["p_value"] is None:
            f.unknown("results", R.STATISTICS_ZERO_RESPONSES, test["name"], required=False)
        p_values.append(Fraction(test["p_value"] or 1))
    alpha = Fraction(request["alpha"])
    if not 0 < alpha < 1 or any(not 0 <= p <= 1 for p in p_values):
        raise OcError(R.STATISTICS_DATA_INVALID, "a probability lies between 0 and 1")
    f.settle("family")
    f.settle("multiplicity")
    sound = f.verdict is Outcome.PASS
    # Tests that were planned but not listed would only make the family larger.
    results = ref.adjusted(p_values, request["correction"])
    report = {
        "schema_version": "1.0",
        "alpha": request["alpha"],
        "correction": request["correction"],
        "planned": request["planned"],
        "tests": [
            {
                "name": test["name"],
                "p_value": test["p_value"],
                "adjusted": rounded(value) if sound and test["p_value"] is not None else None,
                "below_alpha": sound and test["p_value"] is not None and value <= alpha,
            }
            for test, value in zip(tests, results, strict=True)
        ],
        "findings": f.to_list(),
        "verdict": f.verdict.value,
    }
    validate(report, "v1/statistics/family_report.schema.json")
    return report
