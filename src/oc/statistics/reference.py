"""Reference calculations in exact and 50-digit decimal arithmetic.

Binary floating point gives slightly different digits on different machines.
Everything here uses integers, fractions and decimals, so a result is the same
everywhere. Each function names its source; the tests compare them with
published examples and with hand calculations.
"""

from __future__ import annotations

import functools
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Context, Decimal, localcontext
from fractions import Fraction

from oc.core.errors import OcError
from oc.statistics.reasons import StatisticsReason as R

PRECISION = 50
MAX_BINOMIAL = 20_000
_PI = Decimal("3.14159265358979323846264338327950288419716939937510582097494459")
_CONTEXT = Context(prec=PRECISION)
_STEPS = 140  # halvings; enough to reach 40 digits from any starting interval
_TINY = Decimal(10) ** -45


@dataclass(frozen=True, slots=True)
class Interval:
    low: Decimal
    high: Decimal


def _invalid(detail: str) -> OcError:
    return OcError(R.STATISTICS_DATA_INVALID, detail)


def decimal(value: Fraction | int) -> Decimal:
    """A fraction as a decimal of 50 significant digits."""
    fraction = Fraction(value)
    return _CONTEXT.divide(Decimal(fraction.numerator), Decimal(fraction.denominator))


def _root(goal: Callable[[Decimal], Decimal], low: Decimal, high: Decimal) -> Decimal:
    """Where the increasing function `goal` crosses zero."""
    for _ in range(_STEPS):
        middle = (low + high) / 2
        if goal(middle) < 0:
            low = middle
        else:
            high = middle
    return (low + high) / 2


def normal_cdf(z: Decimal) -> Decimal:
    """Marsaglia's series, all terms of one sign (J. Stat. Software 11(4), 2004)."""
    with localcontext(_CONTEXT):
        size, term, total, k = abs(z), abs(z), abs(z), 1
        while term > _TINY:
            k += 2
            term = term * size * size / k
            total += term
        half = total * (-size * size / 2).exp() / (2 * _PI).sqrt()
        return Decimal("0.5") + (half if z >= 0 else -half)


def _tail(confidence: Decimal) -> Decimal:
    if not 0 < confidence < 1:
        raise _invalid("a confidence level lies between 0 and 1")
    with localcontext(_CONTEXT):
        return (1 + confidence) / 2


@functools.lru_cache(maxsize=256)
def normal_quantile(confidence: Decimal) -> Decimal:
    """The two-sided normal multiplier, 1.96 for 0.95."""
    target = _tail(confidence)
    with localcontext(_CONTEXT):
        return _root(lambda z: normal_cdf(z) - target, Decimal(0), Decimal(12))


def t_cdf(t: Decimal, df: int) -> Decimal:
    """Student's t for whole degrees of freedom.

    Abramowitz and Stegun, Handbook of Mathematical Functions, 26.7.3 and 26.7.4,
    with the angle computed from its series.
    """
    with localcontext(_CONTEXT):
        size = abs(t)
        cos2 = df / (df + size * size)
        sin = (1 - cos2).sqrt()
        cos = cos2.sqrt()
        if df % 2:
            term = total = cos if df > 1 else Decimal(0)
            for k in range(3, df - 1, 2):
                term = term * cos2 * (k - 1) / k
                total += term
            inside = 2 / _PI * (_arctan(size / Decimal(df).sqrt()) + sin * total)
        else:
            term = total = Decimal(1)
            for k in range(2, df - 1, 2):
                term = term * cos2 * (k - 1) / k
                total += term
            inside = sin * total
        return (1 + (inside if t >= 0 else -inside)) / 2


def _arctan(x: Decimal) -> Decimal:
    """Euler's series, after halving the angle until it converges quickly."""
    doublings = 0
    while x > Decimal("0.1"):
        x = x / (1 + (1 + x * x).sqrt())
        doublings += 1
    ratio = x * x / (1 + x * x)
    term = total = x / (1 + x * x)
    k = 1
    while term > _TINY:
        term = term * ratio * (2 * k) / (2 * k + 1)
        total += term
        k += 1
    return total * Decimal(2) ** doublings


@functools.lru_cache(maxsize=256)
def t_quantile(confidence: Decimal, df: int) -> Decimal:
    """The two-sided t multiplier, 2.262 for 0.95 and 9 degrees of freedom."""
    target = _tail(confidence)
    if df < 1:
        raise _invalid("a t interval needs at least two independent blocks")
    with localcontext(_CONTEXT):
        high = Decimal(1)
        while t_cdf(high, df) < target:
            high *= 2
        return _root(lambda t: t_cdf(t, df) - target, Decimal(0), high)


def _counts(events: int, total: int) -> None:
    if not 0 <= events <= total or total < 1:
        raise _invalid("events must lie between 0 and a positive total")


def wilson(events: int, total: int, confidence: Decimal) -> Interval:
    """Wilson's score interval for one proportion (JASA 22, 1927)."""
    _counts(events, total)
    z = normal_quantile(confidence)
    with localcontext(_CONTEXT):
        p, z2 = Decimal(events) / total, z * z
        scale = 1 + z2 / total
        middle = (p + z2 / (2 * total)) / scale
        half = z * (p * (1 - p) / total + z2 / (4 * total * total)).sqrt() / scale
        # At the edges rounding could leave a stray digit instead of 0 or 1.
        low = Decimal(0) if events == 0 else middle - half
        high = Decimal(1) if events == total else middle + half
        return Interval(low, high)


def _at_least(events: int, total: int, p: Decimal) -> Decimal:
    """P(X >= events) for a binomial variable."""
    term = (1 - p) ** (total - events) * p**events * math.comb(total, events)
    odds, tail = p / (1 - p), Decimal(0)
    for k in range(events, total + 1):
        tail += term
        term = term * odds * (total - k) / (k + 1)
        if term < _TINY and k > p * total:
            break
    return tail


def clopper_pearson(events: int, total: int, confidence: Decimal) -> Interval:
    """The exact binomial interval (Biometrika 26, 1934). Never too short, often too long."""
    _counts(events, total)
    if total > MAX_BINOMIAL:
        raise OcError(R.STATISTICS_METHOD_UNAVAILABLE, f"more than {MAX_BINOMIAL} observations")
    with localcontext(_CONTEXT):
        alpha = 1 - _tail(confidence)
        low, high = Decimal(0), Decimal(1)
        if events:
            low = _root(lambda p: _at_least(events, total, p) - alpha, Decimal(0), Decimal(1))
        if events < total:
            high = _root(
                lambda p: _at_least(events + 1, total, p) - (1 - alpha), Decimal(0), Decimal(1)
            )
        return Interval(low, high)


def beta_interval(a: int, b: int, mass: Decimal) -> Interval:
    """Equal-tailed beta interval via the integer-shape binomial CDF identity."""
    if min(a, b) < 1 or a + b > 512:
        raise _invalid("positive beta shapes must sum to at most 512")
    upper = _tail(mass)
    with localcontext(_CONTEXT):

        def quantile(target: Decimal) -> Decimal:
            return _root(lambda p: _at_least(a, a + b - 1, p) - target, Decimal(0), Decimal(1))

        return Interval(quantile(1 - upper), quantile(upper))


def newcombe(
    first: tuple[int, int], second: tuple[int, int], confidence: Decimal
) -> tuple[Fraction, Interval]:
    """Difference of two independent proportions, second minus first.

    Newcombe's method 10, without continuity correction (Stat. Med. 17, 1998).
    """
    a, b = wilson(*first, confidence), wilson(*second, confidence)
    difference = Fraction(*second) - Fraction(*first)
    with localcontext(_CONTEXT):
        p, q, d = decimal(Fraction(*first)), decimal(Fraction(*second)), decimal(difference)
        low = d - ((q - b.low) ** 2 + (a.high - p) ** 2).sqrt()
        high = d + ((b.high - q) ** 2 + (p - a.low) ** 2).sqrt()
        return difference, Interval(low, high)


def paired_difference(
    only_first: int, only_second: int, pairs: int, confidence: Decimal
) -> tuple[Fraction, Interval]:
    """Difference of two paired proportions, second minus first.

    Bonett and Price's adjusted Wald interval (J. Educ. Behav. Stat. 37, 2012).
    """
    _counts(only_first + only_second, pairs)
    z = normal_quantile(confidence)
    with localcontext(_CONTEXT):
        p, q = Decimal(only_first + 1) / (pairs + 2), Decimal(only_second + 1) / (pairs + 2)
        middle = q - p
        half = z * ((p + q - middle * middle) / (pairs + 2)).sqrt()
        interval = Interval(max(middle - half, Decimal(-1)), min(middle + half, Decimal(1)))
    return Fraction(only_second - only_first, pairs), interval


def mcnemar(only_first: int, only_second: int) -> Fraction:
    """Exact two-sided p-value for paired changes. 1 if no pair changed."""
    changed = only_first + only_second
    if changed > MAX_BINOMIAL:
        raise OcError(R.STATISTICS_METHOD_UNAVAILABLE, f"more than {MAX_BINOMIAL} changed pairs")
    tail = sum(math.comb(changed, k) for k in range(min(only_first, only_second) + 1))
    return min(Fraction(1), Fraction(2 * tail, 2**changed))


def block_mean(blocks: Sequence[Fraction], confidence: Decimal) -> tuple[Fraction, Interval | None]:
    """Mean of independent blocks with a t interval over the block values.

    For a simulation the blocks are independently seeded batches, and the interval
    is Monte Carlo error. For a survey they are clusters of equal weight.
    """
    if len(blocks) < 2:
        raise _invalid("a t interval needs at least two independent blocks")
    return _block_interval(len(blocks), sum(blocks, Fraction(0)), _squares(blocks), confidence)


def _squares(blocks: Sequence[Fraction]) -> Fraction:
    return sum((value * value for value in blocks), Fraction(0))


def _block_interval(
    count: int, total: Fraction, squares: Fraction, confidence: Decimal
) -> tuple[Fraction, Interval | None]:
    mean = total / count
    variance = (squares - total * mean) / (count * (count - 1))
    # Identical observed blocks do not establish a variance of zero in the population.
    return mean, _around(mean, variance, count - 1, confidence) if variance else None


def block_completion_interval(
    observed: Sequence[Fraction], missing: int, low: Fraction, high: Fraction, confidence: Decimal
) -> Interval | None:
    """Enclose all completed t intervals for block values bounded by low and high.

    The t half-width is proportional to the norm of the centered values. The
    lower endpoint is concave in the missing values and the upper is convex.
    Their extrema occur at vertices of the bounds box. Permuting missing
    values has no effect, so only the number at either bound is needed.
    """
    count = len(observed) + missing
    if (
        missing < 0
        or count < 2
        or low > high
        or any(not low <= value <= high for value in observed)
    ):
        raise _invalid("the completed blocks need a valid range and at least two blocks")
    total, squares = sum(observed, Fraction(0)), _squares(observed)
    intervals: list[Interval] = []
    for at_high in range(missing + 1):
        at_low = missing - at_high
        _, interval = _block_interval(
            count,
            total + at_low * low + at_high * high,
            squares + at_low * low**2 + at_high * high**2,
            confidence,
        )
        if interval is None:
            return None
        intervals.append(interval)
    return Interval(min(item.low for item in intervals), max(item.high for item in intervals))


def clustered_proportion(
    clusters: Sequence[tuple[int, int]], confidence: Decimal
) -> tuple[Fraction, Interval | None, Fraction | None]:
    """A proportion whose rows are dependent within clusters.

    Ratio estimator with its linearized between-cluster variance and G - 1 degrees
    of freedom (Cochran, Sampling Techniques). Also returns the
    design effect. Without observed between-cluster variation the interval and
    design effect are unavailable.
    """
    if len(clusters) < 2:
        raise _invalid("dependence needs at least two clusters to be measured")
    for events, total in clusters:
        _counts(events, total)
    rows = sum(total for _, total in clusters)
    p = Fraction(sum(events for events, _ in clusters), rows)
    residual = sum(((events - p * total) ** 2 for events, total in clusters), Fraction(0))
    count = len(clusters)
    variance = Fraction(count, count - 1) * residual / rows**2
    if not variance:
        return p, None, None
    simple = p * (1 - p) / rows
    interval = _around(p, variance, count - 1, confidence)
    clipped = Interval(max(interval.low, Decimal(0)), min(interval.high, Decimal(1)))
    return p, clipped, variance / simple if simple else None


def _around(middle: Fraction, variance: Fraction, df: int, confidence: Decimal) -> Interval:
    t = t_quantile(confidence, df)
    with localcontext(_CONTEXT):
        half = t * decimal(variance).sqrt()
        return Interval(decimal(middle) - half, decimal(middle) + half)


def adjusted(p_values: Sequence[Fraction], correction: str) -> list[Fraction]:
    """Adjusted p-values. Holm (Scand. J. Stat. 6, 1979) or Bonferroni."""
    size, one = len(p_values), Fraction(1)
    if correction == "none":
        return list(p_values)
    if correction == "bonferroni":
        return [min(one, p * size) for p in p_values]
    result, largest = [one] * size, Fraction(0)
    for rank, index in enumerate(sorted(range(size), key=lambda i: p_values[i])):
        largest = max(largest, min(one, p_values[index] * (size - rank)))
        result[index] = largest
    return result
