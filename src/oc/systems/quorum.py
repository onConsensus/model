"""Exact quorum arithmetic for small, explicit member sets."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from itertools import combinations
from typing import Any

from oc.core.errors import OcError
from oc.systems.reasons import SystemsReason

MAX_MEMBERS = 12


def majority(members: Collection[str]) -> int:
    return len(members) // 2 + 1


def has_majority(present: Iterable[str], members: Collection[str]) -> bool:
    """Repeated or outside names add nothing. An empty set has no majority."""
    known = set(members)
    return len(known & set(present)) >= majority(known) if known else False


def more_than_two_thirds(present: Iterable[str], weights: Mapping[str, int]) -> bool:
    """Strictly more than two thirds of the weight, counting each name once."""
    total = sum(weights.values())
    return total > 0 and 3 * sum(weights[name] for name in set(present) & weights.keys()) > (
        2 * total
    )


def at_least_two_thirds(present: Iterable[str], weights: Mapping[str, int]) -> bool:
    """At least two thirds of the weight, the FFG threshold."""
    total = sum(weights.values())
    return total > 0 and 3 * sum(weights[name] for name in set(present) & weights.keys()) >= (
        2 * total
    )


def missing_for(present: Iterable[str], members: Collection[str]) -> int:
    """How many more members a majority needs."""
    return max(0, majority(set(members)) - len(set(members) & set(present)))


def quorums_of_size(members: Collection[str], size: int) -> list[tuple[str, ...]]:
    names = sorted(set(members))
    if len(names) > MAX_MEMBERS:
        raise OcError(
            SystemsReason.SYSTEMS_TOO_LARGE, f"enumeration stops at {MAX_MEMBERS} members"
        )
    if not 1 <= size <= len(names):
        raise OcError(SystemsReason.SYSTEMS_CASE_INVALID, "quorum size is outside the member set")
    return list(combinations(names, size))


def intersection(
    left: Sequence[Sequence[str]], right: Sequence[Sequence[str]], at_least: int = 1
) -> dict[str, Any]:
    """Check every pair. The witness is the first smallest failing pair."""
    if not left or not right:
        raise OcError(
            SystemsReason.SYSTEMS_CASE_INVALID, "an empty family of quorums proves nothing"
        )
    failing = [
        (sorted(one), sorted(two))
        for one in left
        for two in right
        if len(set(one) & set(two)) < at_least
    ]
    witness = min(failing, key=lambda pair: (len(pair[0]) + len(pair[1]), pair), default=None)
    return {
        "pairs": len(left) * len(right),
        "failing_pairs": len(failing),
        "required_overlap": at_least,
        "holds": not failing,
        "witness": None if witness is None else list(witness),
    }
