"""Rates, intervals and percentiles as exact, reproducible integers."""

from __future__ import annotations

import math
from collections.abc import Sequence
from decimal import ROUND_CEILING, ROUND_FLOOR, Context, Decimal
from fractions import Fraction

MILLION = 1_000_000
_Z = Decimal("1.959963984540054")  # two-sided 95%
_CONTEXT = Context(prec=50)


def rate(numerator: int, denominator: int) -> dict[str, int | None]:
    """A proportion with its 95% Wilson interval, rounded outwards.

    An empty denominator gives null, never 0 or 100%.
    """
    if not 0 <= numerator <= denominator:
        raise ValueError("numerator is outside the denominator")
    if denominator == 0:
        return {
            "numerator": 0,
            "denominator": 0,
            "rate_ppm": None,
            "low_ppm": None,
            "high_ppm": None,
        }
    c = _CONTEXT
    k, n = Decimal(numerator), Decimal(denominator)
    z2 = c.multiply(_Z, _Z)
    variance = c.divide(c.multiply(k, n - k), n)
    half = c.multiply(_Z, c.sqrt(c.add(variance, c.divide(z2, Decimal(4)))))
    centre, scale = c.add(k, c.divide(z2, Decimal(2))), c.divide(Decimal(MILLION), c.add(n, z2))
    low = c.multiply(c.subtract(centre, half), scale)
    high = c.multiply(c.add(centre, half), scale)
    return {
        "numerator": numerator,
        "denominator": denominator,
        "rate_ppm": numerator * MILLION // denominator,
        # At 0 and n the exact bound is 0 and 1; rounding must not move it.
        "low_ppm": 0 if numerator == 0 else max(0, int(low.to_integral_value(ROUND_FLOOR))),
        "high_ppm": MILLION
        if numerator == denominator
        else min(MILLION, int(high.to_integral_value(ROUND_CEILING))),
    }


def percentile(values: Sequence[int], percent: int) -> int | None:
    """Nearest-rank percentile, the same rule as `oc.runtime`. p95 needs 20 values."""
    if not values or (percent > 50 and len(values) * (100 - percent) < 100):
        return None
    rank = -(-len(values) * percent // 100)
    return sorted(values)[rank - 1]


def mcnemar_ppm(first_only: int, second_only: int) -> int:
    """Exact two-sided McNemar p-value from the two discordant counts, rounded up."""
    n = first_only + second_only
    if n == 0:
        return MILLION
    tail = sum(math.comb(n, i) for i in range(min(first_only, second_only) + 1))
    return min(MILLION, math.ceil(Fraction(2 * tail * MILLION, 2**n)))
