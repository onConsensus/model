"""Exact pairwise majority and selection properties of invented inputs."""

from __future__ import annotations

from collections import deque
from fractions import Fraction
from itertools import combinations
from math import comb
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import check_version
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.systems.reasons import SystemsReason as R
from oc.systems.tally import CASE, _check


def _cycle(edges: dict[str, tuple[str, ...]]) -> list[str]:
    for start in sorted(edges):
        queue: deque[tuple[str, ...]] = deque([(start,)])
        visited = {start}
        while queue:
            path = queue.popleft()
            for peer in edges[path[-1]]:
                if peer == start:
                    return [*path, peer]
                if peer not in visited:
                    visited.add(peer)
                    queue.append((*path, peer))
    return []


def pairwise(case: Any) -> dict[str, Any]:
    check_version(case)
    validate(case, CASE)
    _check(case)
    options = sorted(case["options"])
    if (
        len(options) < 2
        or not case["ballots"]
        or any(set(row.get("ranking", ())) != set(options) for row in case["ballots"])
    ):
        raise OcError(R.SYSTEMS_CASE_INVALID, "pairwise majority needs complete strict rankings")
    ballots = [
        ({name: index for index, name in enumerate(ballot["ranking"])}, ballot["count"])
        for ballot in case["ballots"]
    ]
    edges: dict[str, tuple[str, ...]] = dict.fromkeys(options, ())
    comparisons = []
    for a, b in combinations(options, 2):
        before = sum(count for rank, count in ballots if rank[a] < rank[b])
        after = sum(count for rank, count in ballots if rank[b] < rank[a])
        winner = (a if before > after else b) if before != after else None
        if winner == a:
            edges[a] += (b,)
        elif winner == b:
            edges[b] += (a,)
        comparisons.append(
            {
                "left": a,
                "right": b,
                "left_votes": before,
                "right_votes": after,
                "strict_majority": winner,
            }
        )
    winner = next((name for name, below in edges.items() if len(below) == len(options) - 1), None)
    return {
        "schema_version": "1.0",
        "case_digest": digest_object("systems.decision_case", case),
        "scope": case["scope"],
        "comparisons": comparisons,
        "condorcet_winner": winner,
        "strict_majority_cycle": _cycle(edges),
        "scope_limit": "Pairwise relations under the supplied complete rankings.",
    }


def sortition(case: Any) -> dict[str, Any]:
    """Compute marginal inclusion and group nonrepresentation under uniform sampling."""
    check_version(case)
    validate(case, "v1/systems/sortition_case.schema.json")
    groups = {row["group"]: row["eligible"] for row in case["groups"]}
    total, seats = sum(groups.values()), case["seats"]
    if len(groups) != len(case["groups"]) or not 1 <= seats <= total:
        raise OcError(R.SYSTEMS_CASE_INVALID, "committee size or group roster is invalid")
    denominator = comb(total, seats)
    return {
        "schema_version": "1.0",
        "case_digest": digest_object("systems.sortition_case", case),
        "scope": case["scope"],
        "eligible": total,
        "seats": seats,
        "inclusion_probability_per_person": str(Fraction(seats, total)),
        "representation": [
            {
                "group": group,
                "expected_seats": str(Fraction(seats * count, total)),
                "no_seat_probability": str(Fraction(comb(total - count, seats), denominator)),
            }
            for group, count in sorted(groups.items())
        ],
        "draw": "NOT_PERFORMED",
        "scope_limit": "Uniform sampling without replacement from disjoint eligible groups.",
    }
