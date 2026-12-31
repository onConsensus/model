"""Compare a stated number with the measurement behind it, exactly."""

from __future__ import annotations

import re
from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from oc.claims.reasons import ClaimsReason as R

NUMERIC = frozenset({"quantity", "proportion", "rate", "count"})
NEEDS_DENOMINATOR = frozenset({"proportion", "rate", "count"})
_UNIT = re.compile(r"[A-Za-z0-9%°µμ][A-Za-z0-9%°µμ_/ .^*-]*")
_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.([0-9]+))?", re.ASCII)


def _precision(text: str) -> int:
    match = _NUMBER.fullmatch(text)
    return len(match[1]) if match and match[1] else 0


def agrees(stated: str, measured: Fraction) -> bool:
    """Whether `measured` rounds to `stated` at the precision it is stated with."""
    unit = Fraction(1, 10 ** _precision(stated))
    return abs(Fraction(stated) - measured) <= unit / 2


def check_claim(claim: Mapping[str, Any]) -> set[R]:
    """Faults in the claim's own numbers."""
    stated, kind = claim["object"], claim["object"]["type"]
    if kind not in NUMERIC:
        return set()
    if not _NUMBER.fullmatch(stated["value"]):
        return {R.CLAIMS_VALUE_INVALID}
    found: set[R] = set()
    value = Fraction(stated["value"])
    unit = stated["unit"]
    if (
        unit is None
        or not _UNIT.fullmatch(unit)
        or (kind == "proportion" and unit not in ("percent", "ratio"))
    ):
        return {R.CLAIMS_UNIT_MISMATCH}
    if kind in NEEDS_DENOMINATOR and claim["denominator"] is None:
        found.add(R.CLAIMS_DENOMINATOR_MISSING)
    top = 100 if unit == "percent" else 1
    if kind == "proportion" and not 0 <= value <= top:
        found.add(R.CLAIMS_VALUE_INVALID)
    if kind == "count" and (value < 0 or value.denominator != 1):
        found.add(R.CLAIMS_VALUE_INVALID)
    interval = claim["uncertainty"]
    if interval is not None:
        lower, upper = Fraction(interval["lower"]), Fraction(interval["upper"])
        if not lower <= value <= upper or (kind == "proportion" and not 0 <= lower <= upper <= top):
            found.add(R.CLAIMS_UNCERTAINTY_INVALID)
    elif claim["nature"] == "estimate":
        found.add(R.CLAIMS_UNCERTAINTY_MISSING)
    return found


def check_measurement(claim: Mapping[str, Any], evidence: Mapping[str, Any]) -> set[R]:
    """Faults between a claim whose own numbers are sound and one measurement.

    Units are compared, never converted: a conversion is a derivation, and
    belongs in a claim of its own.
    """
    stated, measured = claim["object"], evidence["measurement"]
    if stated["type"] not in NUMERIC:
        return set()
    if measured is None:
        return {R.CLAIMS_MEASUREMENT_MISSING}
    if measured["unit"] != stated["unit"]:
        return {R.CLAIMS_UNIT_MISMATCH}
    found: set[R] = set()
    if stated["type"] in NEEDS_DENOMINATOR:
        if measured["denominator"] is None:
            return {R.CLAIMS_DENOMINATOR_MISSING}
        if measured["denominator"] != claim["denominator"]["value"]:
            found.add(R.CLAIMS_DENOMINATOR_MISMATCH)
        if stated["type"] == "proportion":
            if measured["numerator"] is None:
                return found | {R.CLAIMS_MEASUREMENT_MISSING}
            if not 0 <= measured["numerator"] <= measured["denominator"]:
                return found | {R.CLAIMS_VALUE_INVALID}
            ratio = Fraction(measured["numerator"], measured["denominator"])
            ratio *= 100 if stated["unit"] == "percent" else 1
            if not agrees(measured["value"], ratio) or not agrees(stated["value"], ratio):
                found.add(R.CLAIMS_VALUE_MISMATCH)
    if not agrees(stated["value"], Fraction(measured["value"])):
        found.add(R.CLAIMS_VALUE_MISMATCH)
    return found
