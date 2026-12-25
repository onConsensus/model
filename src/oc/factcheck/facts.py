"""What the evidence says, read again from its source each time."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from oc.core.contracts import SourceRef
from oc.core.errors import OcError
from oc.core.interfaces import Action, RightsEvaluator, RightsResult, SourceResolver
from oc.factcheck.reasons import FactcheckReason as R

# One spelling per unit. Percent and percentage points stay different.
_UNITS = {
    "ns": "nanosecond nanoseconds", "us": "µs μs microsecond microseconds",
    "ms": "millisecond milliseconds", "s": "sec second seconds", "min": "minute minutes",
    "h": "hour hours", "b": "byte bytes", "kb": "kilobyte kilobytes", "mb": "megabyte megabytes",
    "gb": "gigabyte gigabytes", "kib": "kibibytes", "mib": "mebibytes", "%": "percent",
}  # fmt: skip
_ONE = {name: unit for unit, names in _UNITS.items() for name in [unit, *names.split()]}
_FACTORS = (
    {"ns": 1, "us": 1000, "ms": 10**6, "s": 10**9, "min": 60 * 10**9, "h": 3600 * 10**9},
    {"b": 1, "kb": 1000, "mb": 10**6, "gb": 10**9, "kib": 1024, "mib": 1024**2},
)  # fmt: skip


def one_unit(text: str) -> str:
    text = " ".join(text.lower().split())
    text = {"percentage point": "percentage points", "per cent": "percent"}.get(text, text)
    if text in _ONE:
        return _ONE[text]
    # "trials" and "trial" are one unit. Short words such as "loss" keep their s.
    return re.sub(r"(?<=[a-z]{3}[^s])s$", "", text)


def known_unit(text: str) -> bool:
    return text.lower() in _ONE


def factor(one: str, other: str) -> Decimal | None:
    """How many of `other` make one `one`, when both measure the same thing."""
    for table in _FACTORS:
        if one in table and other in table:
            return Decimal(table[one]) / Decimal(table[other])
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


def _number(text: Any) -> Decimal:
    try:
        value = Decimal(str(text))
    except InvalidOperation:
        raise OcError(R.FACTCHECK_EVIDENCE_MISSING, "a recorded value is not a number") from None
    if isinstance(text, bool) or not value.is_finite():
        raise OcError(R.FACTCHECK_EVIDENCE_MISSING, "a recorded value is not a number")
    return value


def _lookup(document: Any, pointer: str) -> Any:
    for step in pointer.split("/")[1:]:
        step = step.replace("~1", "/").replace("~0", "~")
        try:
            document = document[int(step)] if isinstance(document, list) else document[step]
        except (KeyError, IndexError, ValueError, TypeError):
            raise OcError(R.FACTCHECK_EVIDENCE_MISSING, "the source has no such field") from None
    return document


class Evidence:
    """Reads each source once, after asking for permission and checking its digest."""

    def __init__(self, resolver: SourceResolver, rights: RightsEvaluator, policy: str,
                 as_of: str, audience: str = "editor") -> None:  # fmt: skip
        self._resolver, self._rights, self._policy = resolver, rights, policy
        self._as_of, self._audience = as_of, audience
        self._read: dict[SourceRef, bytes] = {}

    def bytes_of(self, source: SourceRef) -> bytes:
        if source not in self._read:
            answer = self._rights.evaluate(
                source, None, Action.RETRIEVE_LOCAL, self._audience, self._as_of, self._policy
            )
            if answer.result is not RightsResult.ALLOW:
                raise OcError(R.FACTCHECK_EVIDENCE_MISSING, f"RIGHTS_{answer.result}")
            try:
                self._read[source] = self._resolver.read(source)
            except OcError as error:
                stale = error.code == "DIGEST_MISMATCH"
                code = R.FACTCHECK_EVIDENCE_STALE if stale else R.FACTCHECK_EVIDENCE_MISSING
                raise OcError(code, str(error.code)) from None
        return self._read[source]

    def fact(self, data: Mapping[str, Any]) -> Fact:
        """The recorded fact, if its source still says so."""
        source = SourceRef.from_dict(data["source"])
        content = self.bytes_of(source)
        value = None if data["value"] is None else _number(data["value"])
        denominator = None if data["denominator"] is None else _number(data["denominator"])
        if data["pointer"] is not None:
            try:
                document = json.loads(content, parse_float=str, parse_constant=str)
            except ValueError:
                raise OcError(R.FACTCHECK_EVIDENCE_MISSING, "the source is not JSON") from None
            for pointer, stated in ((data["pointer"], value),
                                    (data["denominator_pointer"], denominator)):  # fmt: skip
                if pointer is not None and _number(_lookup(document, pointer)) != stated:
                    raise OcError(R.FACTCHECK_EVIDENCE_STALE, "the source has another value")
        return Fact(
            data["fact_id"], source, data["pointer"] or data["place"], value,
            one_unit(data["unit"] or ""), denominator, data["statistic"], data["quantifier"],
            data["effect"], data["missing_cases"], tuple(data["population"]),
            tuple(data["assumptions"]), tuple(data["contradicts"]),
            data["assessment"],
        )  # fmt: skip
