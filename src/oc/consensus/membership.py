"""Explains whether two member sets can both decide during a change."""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from oc.consensus.reasons import ConsensusReason
from oc.core.errors import OcError
from oc.systems.quorum import intersection, majority, quorums_of_size


def explain_change(old: Collection[str], new: Collection[str]) -> dict[str, Any]:
    """Compare every majority of `old` with every majority of `new`.

    The answer covers these two sets only, with majority quorums. A single
    step is safe for these sets if every pair shares a member. Raft has
    further rules, such as finishing one change before the next.
    """
    before, after = set(old), set(new)
    if not before or not after:
        raise OcError(
            ConsensusReason.CONSENSUS_CONFIGURATION_INVALID, "a member set must not be empty"
        )
    result = intersection(
        quorums_of_size(before, majority(before)), quorums_of_size(after, majority(after))
    )
    changed = len(before ^ after)
    return {
        "old": sorted(before),
        "new": sorted(after),
        "added": sorted(after - before),
        "removed": sorted(before - after),
        "single_server_change": changed <= 1,
        "majorities_always_overlap": result["holds"],
        "pairs_checked": result["pairs"],
        "disjoint_pairs": result["failing_pairs"],
        "smallest_disjoint_pair": result["witness"],
        "needs": "a direct change" if result["holds"] else "joint agreement or single steps",
        "scope": "These two member sets with majority quorums, checked exhaustively.",
    }
