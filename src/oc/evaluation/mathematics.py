"""Small exact checks over numbers explicitly identified by an evaluator."""

from __future__ import annotations

import re
from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from oc.core.errors import OcError
from oc.evaluation.reasons import EvaluationReason as R

_INTEGER = re.compile(rb"(?<![\w.])-?\d+(?![\w.])")


def listed_in(payload: bytes, value: int | list[int]) -> bool:
    """Require each labelled integer to occur as an integer in the cited span."""
    # The canonical contract only supports exact, bounded JSON integers.
    numbers = {int(word) for word in _INTEGER.findall(payload) if len(word) <= 17}
    return set(value) <= numbers if isinstance(value, list) else value in numbers


def calculate(spec: Mapping[str, Any]) -> int:
    """Evaluate a closed set of operations. No formula language is evaluated."""
    operator = spec["operation"]
    left, right = (operand["value"] for operand in spec["operands"])
    scale = spec.get("scale", 1)
    if operator == "intersection_count":
        if isinstance(left, list) and isinstance(right, list) and "scale" not in spec:
            return len(set(left) & set(right))
    elif type(left) is int and type(right) is int:
        if operator == "sum" and "scale" not in spec:
            return left + right
        if operator == "difference" and "scale" not in spec:
            return left - right
        if operator == "ratio" and right != 0:
            value = Fraction(left * scale, right)
            if value.denominator == 1:
                return value.numerator
    raise OcError(R.EVALUATION_KEY_MISMATCH, "the calculation has incompatible operands")
