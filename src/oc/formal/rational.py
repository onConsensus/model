"""Exact scalar literals for the bounded scientific language."""

from __future__ import annotations

import re
from fractions import Fraction

from oc.core.errors import OcError
from oc.formal.reasons import FormalReason as Code

INTEGER = re.compile(r"-?[0-9]{1,48}", re.ASCII)
RATIONAL = re.compile(r"-?[0-9]{1,48}(?:/[0-9]{1,48})?", re.ASCII)
MAX_BITS = 4096


def integer(text: str) -> int:
    if not isinstance(text, str) or not INTEGER.fullmatch(text):
        raise OcError(Code.FORMAL_EXPRESSION_INVALID, "expected a bounded decimal integer literal")
    return int(text)


def rational(text: str) -> Fraction:
    if not isinstance(text, str) or not RATIONAL.fullmatch(text):
        raise OcError(Code.FORMAL_EXPRESSION_INVALID, "expected a bounded rational literal")
    try:
        return Fraction(text)
    except ZeroDivisionError:
        raise OcError(Code.FORMAL_EXPRESSION_UNDEFINED, "a rational denominator is zero") from None


def bound(value: int | Fraction) -> None:
    if max(value.numerator.bit_length(), value.denominator.bit_length()) > MAX_BITS:
        raise OcError(Code.FORMAL_COMPUTATION_LIMIT, "an exact result exceeded the bit bound")
