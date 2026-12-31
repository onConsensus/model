"""Exact threshold probabilities in a bounded voting model."""

from __future__ import annotations

import re
from fractions import Fraction
from math import comb
from typing import Any

from oc.core.errors import OcError
from oc.formal.reasons import FormalReason as Code

MAX_VOTERS = 64
RATIONAL = re.compile(r"[0-9]{1,6}(?:/[0-9]{1,6})?")


def threshold_probability(voters: int, threshold: int, chance: str) -> dict[str, Any]:
    """An exact binomial tail under independent, identically distributed votes."""
    if not 1 <= voters <= MAX_VOTERS or not 1 <= threshold <= voters:
        raise OcError(
            Code.FORMAL_PROBABILITY_INPUT_INVALID,
            f"choose 1 to {MAX_VOTERS} voters and a positive threshold within the voter count",
        )
    if not RATIONAL.fullmatch(chance):
        raise OcError(Code.FORMAL_PROBABILITY_INPUT_INVALID, "use a rational chance in [0, 1]")
    try:
        probability = Fraction(chance)
    except ZeroDivisionError:
        raise OcError(
            Code.FORMAL_PROBABILITY_INPUT_INVALID, "the denominator must be positive"
        ) from None
    if not 0 <= probability <= 1:
        raise OcError(Code.FORMAL_PROBABILITY_INPUT_INVALID, "use a rational chance in [0, 1]")
    numerator, denominator = probability.as_integer_ratio()
    rejected = denominator - numerator
    favorable = sum(
        comb(voters, votes) * numerator**votes * rejected ** (voters - votes)
        for votes in range(threshold, voters + 1)
    )
    exact = Fraction(favorable, denominator**voters)
    return {
        "schema_version": "1.0",
        "model": "INDEPENDENT_VOTES_WITH_COMMON_PROBABILITY",
        "standing": "CHECKED_INSTANCE",
        "voters": voters,
        "threshold": threshold,
        "chance": {"numerator": str(numerator), "denominator": str(denominator)},
        "probability": {"numerator": str(exact.numerator), "denominator": str(exact.denominator)},
        "vote_counts_summed": voters - threshold + 1,
    }
