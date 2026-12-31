"""Finite weighted quorum arithmetic for explicitly bounded committees."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from enum import StrEnum
from itertools import combinations
from typing import Any

from oc.consensus.trace import Configuration

MAX_ENUMERATION_MEMBERS = 9


class Threshold(StrEnum):
    MAJORITY = "MAJORITY"
    STRICT_TWO_THIRDS = "STRICT_TWO_THIRDS"
    AT_LEAST_TWO_THIRDS = "AT_LEAST_TWO_THIRDS"


@dataclass(frozen=True, slots=True)
class Committee:
    committee_id: str
    weights: Mapping[str, int]
    threshold: Threshold
    max_faulty_weight: int | None

    @property
    def total(self) -> int:
        return sum(self.weights.values())

    @property
    def supported(self) -> bool:
        # This abstract handoff model uses persistent Byzantine faults.
        bound = self.max_faulty_weight
        return (
            bound is not None
            and 3 * bound < self.total
            and (self.threshold is not Threshold.MAJORITY or bound == 0)
        )

    def weigh(self, signers: frozenset[str]) -> int:
        return sum(self.weights.get(name, 0) for name in signers)

    def has_quorum(self, signers: frozenset[str]) -> bool:
        if not signers <= self.weights.keys():
            return False
        config = Configuration(frozenset(self.weights), weights=self.weights)
        return bool(
            config.check(
                signers,
                self.threshold is Threshold.STRICT_TWO_THIRDS,
                inclusive=self.threshold is Threshold.AT_LEAST_TWO_THIRDS,
            )["holds"]
        )

    def minimal_quorums(self) -> Iterator[frozenset[str]]:
        names = sorted(self.weights)
        for size in range(1, len(names) + 1):
            for subset in combinations(names, size):
                signers = frozenset(subset)
                if self.has_quorum(signers) and not any(
                    self.has_quorum(signers - {name}) for name in subset
                ):
                    yield signers

    def to_dict(self) -> dict[str, Any]:
        return {
            "committee_id": self.committee_id,
            "weights": dict(self.weights),
            "threshold": self.threshold.value,
            "max_faulty_weight": self.max_faulty_weight,
        }


def observed_overlap(
    old: Committee,
    new: Committee,
    old_signers: frozenset[str],
    new_signers: frozenset[str],
) -> dict[str, Any]:
    common = old_signers & new_signers
    before, after = old.weigh(common), new.weigh(common)
    first, second = old.max_faulty_weight, new.max_faulty_weight
    return {
        "signers": sorted(common),
        "old_weight": before,
        "new_weight": after,
        "possibly_all_faulty": (
            None if first is None or second is None else before <= first and after <= second
        ),
    }


def bounded_intersection(old: Committee, new: Committee) -> dict[str, Any]:
    """Minimal quorums suffice because weights are positive in both snapshots."""
    if len(old.weights.keys() | new.weights.keys()) > MAX_ENUMERATION_MEMBERS:
        return {"state": "NOT_ENUMERATED", "member_limit": MAX_ENUMERATION_MEMBERS}
    before, after = tuple(old.minimal_quorums()), tuple(new.minimal_quorums())
    first, second = old.max_faulty_weight, new.max_faulty_weight
    minimum_count = min(len(old.weights), len(new.weights))
    minimum_old, minimum_new = old.total, new.total
    witness = None
    for a in before:
        for b in after:
            common = a & b
            a_weight, b_weight = old.weigh(common), new.weigh(common)
            minimum_count = min(minimum_count, len(common))
            minimum_old, minimum_new = min(minimum_old, a_weight), min(minimum_new, b_weight)
            if witness is None and (
                not common
                or (
                    first is not None
                    and second is not None
                    and a_weight <= first
                    and b_weight <= second
                )
            ):
                witness = {"old": sorted(a), "new": sorted(b)}
    return {
        "state": "ENUMERATED",
        "minimal_pairs_checked": len(before) * len(after),
        "min_common_members": minimum_count,
        "min_old_overlap_weight": minimum_old,
        "min_new_overlap_weight": minimum_new,
        "fault_only_or_disjoint_witness": witness,
        "fault_budgets_known": first is not None and second is not None,
        "assumption": "The same identities remain faulty across these two committees.",
    }
