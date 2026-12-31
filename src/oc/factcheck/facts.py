"""What the evidence says, read again from its source each time."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import Any

from oc.core.canonical import digest_bytes
from oc.core.contracts import SourceRef
from oc.core.errors import OcError
from oc.core.interfaces import Action, RightsEvaluator, RightsResult, SourceResolver
from oc.factcheck.reasons import FactcheckReason as R

# One spelling per unit. Percent and percentage points stay different.
_UNITS = {
    "ns": "nanosecond nanoseconds", "us": "µs μs microsecond microseconds",
    "ms": "millisecond milliseconds", "s": "sec second seconds", "min": "minute minutes",
    "h": "hour hours", "d": "day days", "b": "byte bytes", "kb": "kilobyte kilobytes",
    "mb": "megabyte megabytes",
    "gb": "gigabyte gigabytes", "kib": "kibibytes", "mib": "mebibytes", "%": "percent",
}  # fmt: skip
_ONE = {name: unit for unit, names in _UNITS.items() for name in [unit, *names.split()]}
_FACTORS = (
    {"ns": 1, "us": 1000, "ms": 10**6, "s": 10**9, "min": 60 * 10**9, "h": 3600 * 10**9,
     "d": 86400 * 10**9},
    {"b": 1, "kb": 1000, "mb": 10**6, "gb": 10**9, "kib": 1024, "mib": 1024**2},
)  # fmt: skip


def one_unit(text: str) -> str:
    if "/" in text:
        left, _, right = text.partition("/")
        return f"{one_unit(left)}/{one_unit(right)}"
    if re.fullmatch(r"(?:[kKmMgG](?:i)?)b", text.strip()):
        return text.strip()[:-1].lower() + "bit"
    text = " ".join(text.lower().split())
    text = {"percentage point": "percentage points", "per cent": "percent"}.get(text, text)
    if text in _ONE:
        return _ONE[text]
    # "trials" and "trial" are one unit. Short words such as "loss" keep their s.
    return re.sub(r"(?<=[a-z]{3}[^s])s$", "", text)


def known_unit(text: str) -> bool:
    unit = one_unit(text)
    return unit in _ONE or unit.endswith("bit") or unit == "percentage points"


def factor(one: str, other: str) -> Fraction | None:
    """How many of `other` make one `one`, when both measure the same thing."""
    if one.count("/") == other.count("/") == 1:
        number, period = one.split("/")
        target_number, target_period = other.split("/")
        numerator = _simple_factor(number, target_number)
        denominator = _simple_factor(period, target_period)
        return numerator / denominator if numerator and denominator else None
    return _simple_factor(one, other)


def _simple_factor(one: str, other: str) -> Fraction | None:
    if one == other:
        return Fraction(1)
    for table in _FACTORS:
        if one in table and other in table:
            return Fraction(table[one], table[other])
    return None


@dataclass(frozen=True, slots=True)
class Fact:
    """A result with everything a statement about it can get wrong."""

    fact_id: str
    source: SourceRef
    where: str
    value: Decimal | None
    unit: str
    denominator: Decimal | None
    statistic: str | None
    quantifier: str | None
    effect: str | None
    missing: int | None
    population: tuple[str, ...]
    assumptions: tuple[str, ...]
    contradicts: tuple[str, ...]
    assessment: str | None = None
    uncertainty_required: bool = False


def numeric_value(text: Any) -> Decimal:
    try:
        value = Decimal(str(text))
    except InvalidOperation:
        raise OcError(R.FACTCHECK_EVIDENCE_MISSING, "a recorded value is not a number") from None
    if (
        isinstance(text, bool)
        or not value.is_finite()
        or len(value.as_tuple().digits) > 160
        or abs(value.adjusted()) > 160
    ):
        raise OcError(R.FACTCHECK_EVIDENCE_MISSING, "a recorded value is not a number")
    return value


def _lookup(document: Any, pointer: str) -> Any:
    if pointer and (not pointer.startswith("/") or re.search(r"~(?![01])", pointer)):
        raise OcError(R.FACTCHECK_EVIDENCE_MISSING, "the field locator is not a JSON pointer")
    for step in pointer.split("/")[1:]:
        step = step.replace("~1", "/").replace("~0", "~")
        try:
            if isinstance(document, list):
                if not re.fullmatch(r"0|[1-9][0-9]*", step):
                    raise ValueError
                document = document[int(step)]
            elif isinstance(document, dict):
                document = document[step]
            else:
                raise TypeError
        except (KeyError, IndexError, ValueError, TypeError):
            raise OcError(R.FACTCHECK_EVIDENCE_MISSING, "the source has no such field") from None
    return document


def _unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
    values = dict(items)
    if len(values) != len(items):
        raise ValueError("a JSON key repeats")
    return values


class Evidence:
    """Reads each source once, after asking for permission and checking its digest."""

    def __init__(self, resolver: SourceResolver, rights: RightsEvaluator, policy: str,
                 as_of: str, audience: str = "editor") -> None:  # fmt: skip
        self._resolver, self._rights, self._policy = resolver, rights, policy
        self._as_of, self._audience = as_of, audience
        self._read: dict[SourceRef, bytes] = {}

    @property
    def as_of(self) -> str:
        return self._as_of

    @property
    def policy_revision(self) -> str:
        return self._policy

    def bytes_of(self, source: SourceRef) -> bytes:
        if source not in self._read:
            answer = self._rights.evaluate(
                source, None, Action.RETRIEVE_LOCAL, self._audience, self.as_of, self._policy
            )
            if answer.result is not RightsResult.ALLOW or answer.policy_revision != self._policy:
                raise OcError(R.FACTCHECK_EVIDENCE_MISSING, f"RIGHTS_{answer.result}")
            try:
                content = self._resolver.read(source)
            except OcError as error:
                stale = error.code == "DIGEST_MISMATCH"
                code = R.FACTCHECK_EVIDENCE_STALE if stale else R.FACTCHECK_EVIDENCE_MISSING
                raise OcError(code, str(error.code)) from None
            if digest_bytes(content) != source.digest:
                raise OcError(R.FACTCHECK_EVIDENCE_STALE, "the source bytes changed")
            self._read[source] = content
        return self._read[source]

    def json_at(self, source: SourceRef, pointer: str) -> Any:
        """Read a field from permitted, exact source bytes."""
        content = self.bytes_of(source)
        try:
            document = json.loads(content, parse_float=str, object_pairs_hook=_unique)
        except (ValueError, RecursionError):
            raise OcError(
                R.FACTCHECK_EVIDENCE_MISSING, "the source has invalid or ambiguous JSON"
            ) from None
        return _lookup(document, pointer)

    def fact(self, data: Mapping[str, Any]) -> Fact:
        """The recorded fact, if its source still says so."""
        source = SourceRef.from_dict(data["source"])
        self.bytes_of(source)
        value = None if data["value"] is None else numeric_value(data["value"])
        denominator = None if data["denominator"] is None else numeric_value(data["denominator"])
        fields = ((data["pointer"], value), (data["denominator_pointer"], denominator))
        for pointer, stated in fields:
            if pointer is not None and numeric_value(self.json_at(source, pointer)) != stated:
                raise OcError(R.FACTCHECK_EVIDENCE_STALE, "the source has another value")
        if any(stated is not None and pointer is None for pointer, stated in fields):
            raise OcError(
                R.FACTCHECK_EVIDENCE_MISSING, "a numerical value lacks a machine-readable locator"
            )
        if denominator is not None and denominator <= 0:
            raise OcError(R.FACTCHECK_EVIDENCE_MISSING, "the denominator is not positive")
        return Fact(
            data["fact_id"], source,
            data["pointer"] if data["pointer"] is not None else (data["place"] or ""), value,
            one_unit(data["unit"] or ""), denominator, data["statistic"], data["quantifier"],
            data["effect"], data["missing_cases"], tuple(data["population"]),
            tuple(data["assumptions"]), tuple(data["contradicts"]),
            data["assessment"], bool(data.get("uncertainty_required", False)),
        )  # fmt: skip
