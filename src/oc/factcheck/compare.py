"""Compare one statement with one fact, each question on its own."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal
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
_POWERS = frozenset(Decimal(10) ** n for n in range(-12, 13) if n) | {
    Decimal(n) for n in (60, 1024, 3600)
}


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
    return format(value.normalize(), "f") if value else "0"


def _rounds_to(value: Decimal, shown: Number) -> bool:
    step = Decimal(1).scaleb(-shown.places)
    return shown.value in {
        value.quantize(step, ROUND_HALF_UP),
        value.quantize(step, ROUND_HALF_EVEN),
    }


def _unit(number: Number, fact: Fact, header: str) -> str:
    """The unit as written after the number, or in the table header."""
    if number.percent:
        return "percentage points" if "point" in number.after else "%"
    after = re.sub(r"^[\s-]+", "", number.after)
    size = max(len(fact.unit.split()), 1)
    words = re.match(r"[^\W\d]+" + r"(?:\s+[^\W\d]+)?" * (size - 1), after)
    if words and (one_unit(words[0]) == fact.unit or known_unit(words[0].split()[0])):
        written = words[0] if one_unit(words[0]) == fact.unit else words[0].split()[0]
        return one_unit(written)
    if found := re.search(r"\(([^()]+)\)\s*$", header):
        return one_unit(found[1])
    named = {one_unit(w) for w in re.findall(r"[^\W\d_]+", header)}
    return fact.unit if fact.unit in named else ""


def _target(fact: Fact, number: Number) -> Decimal | None:
    """What a correct number would show. A percentage of a count is worked out exactly."""
    if fact.value is None:
        return None
    if number.percent and fact.unit != "%" and fact.denominator:
        return fact.value * 100 / fact.denominator
    return fact.value


def _numbers(text: str, fact: Fact, header: str) -> Iterator[Finding]:
    if fact.value is None:
        return
    # "four servers" names the population. It is not a result.
    for phrase in (*fact.population, *fact.assumptions):
        text = re.sub(rf"\b{re.escape(phrase)}\b", " ", text, flags=re.IGNORECASE)
    found = numbers(text)
    if not found:
        yield _ask("value", R.FACTCHECK_VALUE_UNSTATED, show(fact.value))
        return

    def distance(number: Number) -> tuple[bool, bool, Decimal]:
        target, unit = _target(fact, number) or Decimal(0), _unit(number, fact, header)
        same = _rounds_to(target * (factor(fact.unit, unit) or 1), number)
        return not same, unit != fact.unit, abs(target - number.value)

    number = min(found, key=distance)
    target = _target(fact, number)
    assert target is not None  # noqa: S101 - fact.value was checked above
    unit = _unit(number, fact, header)
    derived = number.percent and fact.unit != "%"
    if number.value == target:
        yield _pass("value", show(target), show(number.value))
    elif _rounds_to(target, number):
        yield _pass("rounding", show(target), show(number.value))
    elif abs(target - number.value) < Decimal(1).scaleb(-number.places):
        yield _fail("rounding", R.FACTCHECK_ROUNDING_DIFFERS, show(target), show(number.value))
    else:
        convert = factor(fact.unit, unit) if unit and unit != fact.unit else None
        if convert and _rounds_to(target * convert, number):
            yield _pass("scale", f"{show(target)} {fact.unit}", f"{show(number.value)} {unit}")
            unit = fact.unit
        elif target and number.value and _scaled(number.value / target):
            yield _fail("scale", R.FACTCHECK_SCALE_DIFFERS, show(target), show(number.value))
        else:
            yield _fail("value", R.FACTCHECK_VALUE_DIFFERS, show(target), show(number.value))
    if fact.unit and not derived:
        if not unit:
            yield _ask("unit", R.FACTCHECK_UNIT_UNSTATED, fact.unit)
        elif unit != fact.unit:
            yield _fail("unit", R.FACTCHECK_UNIT_DIFFERS, fact.unit, unit)
        else:
            yield _pass("unit", fact.unit, unit)
    if fact.denominator is not None:
        others = {n.value for n in found} | {n.of for n in found}
        if number.of is not None and number.of != fact.denominator:
            yield _fail("denominator", R.FACTCHECK_DENOMINATOR_DIFFERS, show(fact.denominator),
                        show(number.of))  # fmt: skip
        elif fact.denominator in others:
            yield _pass("denominator", show(fact.denominator), show(fact.denominator))
        else:
            yield _ask("denominator", R.FACTCHECK_DENOMINATOR_UNSTATED, show(fact.denominator))


def _scaled(ratio: Decimal) -> bool:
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
    if negated(text) and (scope or link):
        yield _ask("scope", R.FACTCHECK_NEGATION)
        return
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
    return tuple(found)
