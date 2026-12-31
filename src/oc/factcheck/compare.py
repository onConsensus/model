"""Compare one statement with one fact, each question on its own."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, replace
from decimal import Decimal, localcontext
from fractions import Fraction
from typing import Protocol

from oc.bibliography.library import fold
from oc.core.contracts import Outcome
from oc.factcheck.facts import Fact, factor, known_unit, one_unit
from oc.factcheck.plan import (
    EFFECT,
    STRENGTH,
    Number,
    effect,
    negated,
    numbers,
    quantifier,
    statistics,
    tested,
)
from oc.factcheck.reasons import FactcheckReason as R

_LEFT_OUT = re.compile(
    r"\b(?:exclud\w*|missing|omit\w*|dropped|fail\w*|did not finish|left out|incomplete)\b", re.I
)
_POWERS = frozenset(Fraction(10) ** n for n in range(-12, 13) if n) | {
    Fraction(n) for n in (60, 1024, 3600)
}
_MAGNITUDE = re.compile(r"^\s*(thousand|million|billion|trillion)\b", re.I)
_MAGNITUDES = {"thousand": 3, "million": 6, "billion": 9, "trillion": 12}
_UNCERTAINTY = re.compile(
    r"\b(?:(?:confidence|credible) interval|standard error|margin of error)\b|±", re.I
)


@dataclass(frozen=True, slots=True)
class Finding:
    question: str
    outcome: Outcome
    code: str | None = None
    expected: str = ""
    observed: str = ""


class StatisticalValidator(Protocol):
    """The statistics area (#15) answers whether evidence carries a statistical claim."""

    def supports(self, fact: Fact, statement: str) -> Outcome: ...


def _pass(question: str, expected: str = "", observed: str = "") -> Finding:
    return Finding(question, Outcome.PASS, None, expected, observed)


def _fail(question: str, code: R, expected: str, observed: str) -> Finding:
    return Finding(question, Outcome.FAIL, code.value, expected, observed)


def _ask(question: str, code: R, expected: str = "", observed: str = "") -> Finding:
    return Finding(question, Outcome.UNKNOWN, code.value, expected, observed)


def show(value: Decimal) -> str:
    text = format(value, "f") if value else "0"
    return text.rstrip("0").rstrip(".") if "." in text else text


def _rounds_to(value: Fraction, shown: Number) -> bool:
    # Exact calculation, including ties after a unit conversion.
    scale = Fraction(10) ** shown.places
    scaled = abs(value * scale)
    whole, remainder = divmod(scaled.numerator, scaled.denominator)
    twice = remainder * 2
    nearest = {whole + int(twice >= scaled.denominator)}
    if twice == scaled.denominator:
        nearest.add(whole + whole % 2)
    return abs(Fraction(shown.value) * scale) in nearest and (
        shown.value == 0 or (shown.value < 0) == (value < 0)
    )


def _unit(number: Number, fact: Fact, header: str) -> str:
    """The unit as written after the number, or in the table header."""
    if number.percent:
        return (
            "percentage points" if re.match(r"\s*percentage points?\b", number.after, re.I) else "%"
        )
    after = re.sub(r"^[\s-]+", "", number.after)
    if rate := re.match(r"([^\W\d]+)\s*/\s*([^\W\d]+)", after):
        return one_unit(rate[0])
    size = max(len(fact.unit.split()), 1)
    words = re.match(r"[^\W\d]+" + r"(?:\s+[^\W\d]+)?" * (size - 1), after)
    if words and (one_unit(words[0]) == fact.unit or known_unit(words[0].split()[0])):
        written = words[0] if one_unit(words[0]) == fact.unit else words[0].split()[0]
        return one_unit(written)
    if found := re.search(r"\(([^()]+)\)\s*$", header):
        return one_unit(found[1])
    named = {one_unit(w) for w in re.findall(r"[^\W\d_]+", header)}
    return fact.unit if fact.unit in named else ""


def _derived_count(fact: Fact, number: Number, unit: str) -> bool:
    return bool(
        unit == "%"
        and number.of is not None
        and fact.denominator
        and fact.value is not None
        and (not fact.unit or not known_unit(fact.unit) and "/" not in fact.unit)
        and 0 <= fact.value <= fact.denominator
        and fact.value == fact.value.to_integral_value()
    )


def _target(fact: Fact, number: Number, unit: str) -> Decimal | None:
    """What a correct number would show. A percentage of a count is worked out exactly."""
    if fact.value is None:
        return None
    if _derived_count(fact, number, unit) and fact.denominator:
        return fact.value * 100 / fact.denominator
    return fact.value


def _numbers(text: str, fact: Fact, header: str) -> Iterator[Finding]:
    if fact.value is None:
        if numbers(text):
            yield _ask("evidence", R.FACTCHECK_EVIDENCE_MISSING)
        return
    # "four servers" names the population. It is not a result.
    for phrase in (*fact.population, *fact.assumptions):
        text = re.sub(rf"\b{re.escape(phrase)}\b", " ", text, flags=re.IGNORECASE)
    found = numbers(text)
    if not found:
        yield _ask("value", R.FACTCHECK_VALUE_UNSTATED, show(fact.value))
        return
    if any(len(n.value.as_tuple().digits) > 160 or abs(n.value.adjusted()) > 160 for n in found):
        yield _ask("value", R.FACTCHECK_VALUE_UNSTATED, show(fact.value))
        return

    def expanded(number: Number) -> Number:
        match = _MAGNITUDE.match(number.after)
        if match is None or number.percent:
            return number
        power = _MAGNITUDES[match[1].lower()]
        return replace(number, value=number.value.scaleb(power), places=number.places - power,
                       after=number.after[match.end():])  # fmt: skip

    found = tuple(map(expanded, found))
    if len(found) > 1:
        yield _ask("value", R.FACTCHECK_NUMBERS_AMBIGUOUS)

    def distance(number: Number) -> tuple[bool, bool, Decimal]:
        unit = _unit(number, fact, header)
        target = _target(fact, number, unit) or Decimal(0)
        same = _rounds_to(Fraction(target) * (factor(fact.unit, unit) or 1), number)
        return not same, unit != fact.unit, abs(target - number.value)

    number = min(found, key=distance)
    unit = _unit(number, fact, header)
    target = _target(fact, number, unit)
    assert target is not None  # noqa: S101 - fact.value was checked above
    derived = _derived_count(fact, number, unit)
    convert = factor(fact.unit, unit) if unit and unit != fact.unit else None
    comparable = Fraction(target) * (convert or 1)
    actual = Fraction(number.value)
    if convert and _rounds_to(comparable, number):
        yield _pass("scale", f"{show(target)} {fact.unit}", f"{show(number.value)} {unit}")
        unit = fact.unit
    elif actual == comparable:
        yield _pass("value", show(target), show(number.value))
    elif _rounds_to(comparable, number):
        yield _pass("rounding", show(target), show(number.value))
    elif abs(comparable - actual) < Fraction(10) ** -number.places:
        yield _fail("rounding", R.FACTCHECK_ROUNDING_DIFFERS, show(target), show(number.value))
    elif comparable and actual and _scaled(actual / comparable):
        yield _fail("scale", R.FACTCHECK_SCALE_DIFFERS, show(target), show(number.value))
    else:
        yield _fail("value", R.FACTCHECK_VALUE_DIFFERS, show(target), show(number.value))
    if (fact.unit or unit) and not derived:
        if not unit:
            yield _ask("unit", R.FACTCHECK_UNIT_UNSTATED, fact.unit)
        elif unit != fact.unit:
            yield _fail("unit", R.FACTCHECK_UNIT_DIFFERS, fact.unit, unit)
        else:
            yield _pass("unit", fact.unit, unit)
    if fact.denominator is not None:
        if number.of is not None and number.of != fact.denominator:
            yield _fail("denominator", R.FACTCHECK_DENOMINATOR_DIFFERS, show(fact.denominator),
                        show(number.of))  # fmt: skip
        elif number.of == fact.denominator:
            yield _pass("denominator", show(fact.denominator), show(fact.denominator))
        else:
            yield _ask("denominator", R.FACTCHECK_DENOMINATOR_UNSTATED, show(fact.denominator))


def _scaled(ratio: Fraction) -> bool:
    return any(abs(r - p) <= abs(p) / 100 for r in (ratio, 1 / ratio) for p in _POWERS)


def _words(text: str, fact: Fact) -> Iterator[Finding]:
    stated = statistics(text)
    if fact.statistic and stated:
        same = fact.statistic in stated or {fact.statistic, *stated} <= {"mean", "average"}
        yield (
            _pass("statistic", fact.statistic, stated[0])
            if same
            else _fail("statistic", R.FACTCHECK_STATISTIC_DIFFERS, fact.statistic, stated[0])
        )
    scope, link = quantifier(text), effect(text)
    if scope:
        known = STRENGTH.get(fact.quantifier or "", -1)
        yield (_pass("scope", fact.quantifier or "", scope[1]) if STRENGTH[scope[0]] <= known else
               _fail("scope", R.FACTCHECK_QUANTIFIER_STRONGER, fact.quantifier or "not recorded",
                     scope[1]))  # fmt: skip
    if link:
        known = EFFECT.get(fact.effect or "", -1)
        yield (_pass("inference", fact.effect or "", link[1]) if EFFECT[link[0]] <= known else
               _fail("inference", R.FACTCHECK_CAUSE_UNSUPPORTED, fact.effect or "not recorded",
                     link[1]))  # fmt: skip


def compare(
    text: str, fact: Fact, *, article: str = "", header: str = "", prose: bool = True,
    validator: StatisticalValidator | None = None,
) -> tuple[Finding, ...]:  # fmt: skip
    """`article` is the whole text: an assumption may be stated anywhere in it."""
    if negated(text):
        return (_ask("scope", R.FACTCHECK_NEGATION),)
    with localcontext(prec=512):
        found = [*_numbers(text, fact, header), *_words(text, fact)]
    if prose:
        near, whole = f" {fold(text)} ", f" {fold(article or text)} "
        if fact.population and not any(f" {fold(p)} " in near for p in fact.population):
            found.append(_ask("population", R.FACTCHECK_POPULATION_UNSTATED, fact.population[0]))
        for name in fact.assumptions:
            if f" {fold(name)} " not in whole:
                found.append(_ask("assumption", R.FACTCHECK_ASSUMPTION_UNSTATED, name))
        if fact.missing and not _LEFT_OUT.search(article or text):
            found.append(
                _ask("missing_cases", R.FACTCHECK_MISSING_CASES_UNSTATED, str(fact.missing))
            )
        if fact.uncertainty_required and not _UNCERTAINTY.search(text):
            found.append(_ask("uncertainty", R.FACTCHECK_UNCERTAINTY_UNSTATED))
        if tested(text):
            answer = validator.supports(fact, text) if validator else Outcome.UNKNOWN
            found.append(
                _pass("statistics")
                if answer is Outcome.PASS
                else Finding(
                    "statistics",
                    answer,
                    R.FACTCHECK_STATISTICS_UNAVAILABLE.value
                    if answer is Outcome.UNKNOWN
                    else R.FACTCHECK_STATISTICS_UNSUPPORTED.value,
                )
            )
    if fact.contradicts:
        found.append(_ask("sources", R.FACTCHECK_SOURCES_DISAGREE, fact.fact_id,
                          ", ".join(fact.contradicts)))  # fmt: skip
    return tuple(found) if found else (_ask("evidence", R.FACTCHECK_EVIDENCE_MISSING),)
