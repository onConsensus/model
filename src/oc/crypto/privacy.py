"""Reads the parameters behind a statistical privacy statement."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from decimal import Context, Decimal
from fractions import Fraction
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import check_version
from oc.core.errors import OcError, Reason
from oc.core.schema import validate
from oc.crypto.reasons import CryptoReason
from oc.crypto.support import MATCHES, Shelf, primitive

RESPONSE = "randomized-response"
SIZE = re.compile(r"[0-9]{1,12}(\.[0-9]{1,18}|/[1-9][0-9]{0,11})?")
CONTEXT = Context(prec=50)
MOST_EXACT = 64  # Larger powers are compared as decimals.

type Epsilon = Mapping[str, str]


def _decimal(value: Fraction) -> Decimal:
    return CONTEXT.divide(Decimal(value.numerator), Decimal(value.denominator))


def _smaller(one: Epsilon, two: Epsilon) -> bool:
    """Whether `one` is below `two`. Exact unless the forms differ, then to 50 digits."""
    first, second = Fraction(one["value"]), Fraction(two["value"])
    if one["form"] == two["form"]:
        return first < second
    left, right = _decimal(first), _decimal(second)
    if one["form"] == "LN":
        return CONTEXT.ln(left) < right
    return left < CONTEXT.ln(right)


def _too_low(stated: Epsilon, ratio: Fraction, reports: int) -> bool:
    """Whether `stated` is below `reports` times the logarithm of `ratio`."""
    if reports <= MOST_EXACT:
        return _smaller(stated, {"form": "LN", "value": str(ratio**reports)})
    value = _decimal(Fraction(stated["value"]))
    loss = CONTEXT.multiply(Decimal(reports), CONTEXT.ln(_decimal(ratio)))
    return (CONTEXT.ln(value) if stated["form"] == "LN" else value) < loss


def _write(value: Fraction) -> str | None:
    """A decimal if it ends, else a fraction. None if it is too long for the contract."""
    text = str(value)
    if value.denominator != 1:
        shown = format(_decimal(value), "f")
        if Fraction(shown) == value:
            text = shown
    return text if SIZE.fullmatch(text) else None


def basic_sum(releases: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    """Add up epsilon and delta. None if they cannot be written down exactly."""
    if any(not _epsilon_known(item["epsilon"]) or item["delta"] is None for item in releases):
        return None
    forms = {item["epsilon"]["form"] for item in releases}
    if len(forms) != 1:
        return None
    form = forms.pop()
    total = Fraction(int(form == "LN"))
    for item in releases:
        value = Fraction(item["epsilon"]["value"])
        total = total * value if form == "LN" else total + value
    epsilon = _write(total)
    delta = _write(sum((Fraction(item["delta"]) for item in releases), Fraction(0)))
    if epsilon is None or delta is None:
        return None
    return {"epsilon": {"form": form, "value": epsilon}, "delta": delta}


def assess_privacy(
    record: Any, use: str | None = None, shelf: Shelf | None = None
) -> dict[str, Any]:
    check_version(record)
    validate(record, "v1/crypto/privacy_record.schema.json")
    shelf = shelf or Shelf()
    codes = primitive(record, "privacy")
    provenance, why = shelf.check(record["support"])
    codes += why
    releases = record["releases"]
    names = [item["release_id"] for item in releases]
    if len(set(names)) != len(names):
        raise OcError(Reason.DUPLICATE_ID, "release listed twice", where="/releases")

    missing = _missing(record)
    if missing:
        codes.append(CryptoReason.CRYPTO_PRIVACY_INCOMPLETE)
    if record["other_releases"] != "NONE":
        codes.append(CryptoReason.CRYPTO_RELEASES_UNLISTED)
    total = None
    if (
        "accounting" not in missing
        and releases
        and all(_epsilon_known(item["epsilon"]) and item["delta"] is not None for item in releases)
    ):
        total = basic_sum(releases)
        if total is None:
            codes.append(CryptoReason.CRYPTO_PRIVACY_TOTAL_UNRESOLVED)
    wrong = _contradictions(record, total)
    codes += wrong
    if wrong:
        parameters = "INCONSISTENT"
    elif missing or total is None or record["other_releases"] != "NONE":
        parameters = "INCOMPLETE"
    else:
        parameters = "COMPLETE"

    permitted = "UNKNOWN"
    if use is not None and record["permitted_uses"] is not None:
        if use not in record["permitted_uses"]:
            permitted = "NOT_PERMITTED"
            codes.append(CryptoReason.CRYPTO_USE_NOT_PERMITTED)
        elif parameters == "COMPLETE" and provenance == MATCHES:
            permitted = "PERMITTED"
    if permitted == "UNKNOWN":
        codes.append(CryptoReason.CRYPTO_USE_UNKNOWN)
    result = {
        "schema_version": "1.0",
        "record_id": record["record_id"],
        "record_digest": digest_object("privacy_record", record),
        "parameters": parameters,
        "missing": missing,
        "total": total,
        "use": permitted,
        "provenance": provenance,
        "reason_codes": sorted(set(codes)),
        "implementation_conformance": "NOT_ESTABLISHED",
        "data_authorization": "NOT_ESTABLISHED",
    }
    validate(result, "v1/crypto/privacy_assessment.schema.json")
    return result


def _missing(record: Mapping[str, Any]) -> list[str]:
    releases = record["releases"]
    published = record["total"]
    statements = [*releases, *([published] if published is not None else [])]
    absent = {
        "mechanism": record["card_id"] is None,
        "model": record["model"] == "UNKNOWN",
        "unit": record["unit"] is None,
        "neighbours": record["neighbours"] is None,
        "contribution_bound": record["contribution_bound"] is None,
        "flip_probability": (record["card_id"] == RESPONSE and record["flip_probability"] is None),
        "releases": not releases,
        "epsilon": any(not _epsilon_known(item["epsilon"]) for item in statements),
        "delta": any(item["delta"] is None for item in statements),
        "accounting": len(releases) > 1 and record["accounting"] is None,
    }
    return sorted(name for name, gone in absent.items() if gone)


def _epsilon_known(value: Mapping[str, Any] | None) -> bool:
    return value is not None and value["value"] is not None


def _contradictions(record: Mapping[str, Any], total: Mapping[str, Any] | None) -> list[str]:
    codes: list[str] = []
    published = record["total"]
    stated = [*record["releases"], *([published] if published else [])]
    epsilons = [item["epsilon"] for item in stated if _epsilon_known(item["epsilon"])]
    deltas = [Fraction(item["delta"]) for item in stated if item["delta"] is not None]
    flip = None if record["flip_probability"] is None else Fraction(record["flip_probability"])
    if (
        any(e["form"] == "LN" and Fraction(e["value"]) < 1 for e in epsilons)
        or any(delta >= 1 for delta in deltas)
        or (total is not None and Fraction(total["delta"]) >= 1)
        or (flip is not None and not 0 < flip <= Fraction(1, 2))
    ):
        # The comparisons below would have no meaning.
        return [CryptoReason.CRYPTO_PRIVACY_OUT_OF_RANGE]
    if flip is not None:
        # One report kept with probability 1 - p has a loss of ln((1 - p) / p),
        # and a unit can give several.
        ratio, reports = (1 - flip) / flip, record["contribution_bound"] or 1
        each = [item["epsilon"] for item in record["releases"] if _epsilon_known(item["epsilon"])]
        if any(_too_low(epsilon, ratio, reports) for epsilon in each):
            codes.append(CryptoReason.CRYPTO_PRIVACY_UNDERSTATED)
    if published and total:
        low_epsilon = _epsilon_known(published["epsilon"]) and _smaller(
            published["epsilon"], total["epsilon"]
        )
        low_delta = published["delta"] is not None and Fraction(published["delta"]) < Fraction(
            total["delta"]
        )
        if low_epsilon or low_delta:
            codes.append(CryptoReason.CRYPTO_PRIVACY_UNDERSTATED)
    return codes
