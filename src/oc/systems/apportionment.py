"""Exact, bounded apportionment of synthetic weights to seats."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from fractions import Fraction
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import check_version
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.systems.reasons import SystemsReason as R

CONTRACT = "v1/systems/apportionment_case.schema.json"


def quota_parts(weights: Mapping[str, int], seats: int) -> dict[str, tuple[int, int]]:
    total = sum(weights.values())
    return {name: divmod(seats * weight, total) for name, weight in weights.items()}


def _pick(tied: Sequence[str], tie_order: Sequence[str]) -> str | None:
    if len(tied) == 1:
        return tied[0]
    return next((name for name in tie_order if name in tied), None)


def _split_remainders(
    parts: Mapping[str, tuple[int, int]],
    seats: int,
    order: Sequence[str],
) -> tuple[dict[str, int], list[dict[str, Any]], list[str]]:
    allocated = {name: whole for name, (whole, _) in parts.items()}
    unassigned = seats - sum(allocated.values())
    ranking = sorted(parts, key=lambda name: (-parts[name][1], name))
    decisions: list[dict[str, Any]] = []
    while unassigned:
        top = parts[ranking[0]][1]
        tied = [name for name in ranking if parts[name][1] == top]
        if len(tied) > unassigned:
            selected = [name for name in order if name in tied][:unassigned]
            if not selected:
                return allocated, decisions, tied
        else:
            selected = tied
        for name in selected:
            allocated[name] += 1
        decisions.append({"remainder_numerator": top, "tied": tied, "selected": selected})
        unassigned -= len(selected)
        ranking = [name for name in ranking if name not in tied]
    return allocated, decisions, []


def _highest_averages(
    weights: Mapping[str, int],
    seats: int,
    order: Sequence[str],
    method: str,
) -> tuple[dict[str, int], list[dict[str, Any]], list[str]]:
    allocated = dict.fromkeys(weights, 0)
    decisions = []
    seat = 1
    while seat <= seats:
        priorities = {
            name: Fraction(
                weight, allocated[name] + 1 if method == "DHONDT" else 2 * allocated[name] + 1
            )
            for name, weight in weights.items()
        }
        highest = max(priorities.values())
        tied = [name for name in weights if priorities[name] == highest]
        # With enough seats remaining, each tied group must receive one before
        # any of their reduced priorities can become highest.
        if not order and len(tied) <= seats - seat + 1:
            selected = tied
        else:
            picked = _pick(tied, order)
            selected = [] if picked is None else [picked]
        decisions.append(
            {"seat": seat, "priority": str(highest), "tied": tied, "selected": selected}
        )
        if not selected:
            return allocated, decisions, tied
        for name in selected:
            allocated[name] += 1
        seat += len(selected)
    return allocated, decisions, []


def allocate(case: Any) -> dict[str, Any]:
    check_version(case)
    validate(case, CONTRACT)
    weights = {
        row["group"]: row["weight"] for row in sorted(case["groups"], key=lambda r: r["group"])
    }
    seats, method, order = case["seats"], case["method"], case["tie_order"]
    if len(weights) != len(case["groups"]) or not sum(weights.values()):
        raise OcError(
            R.SYSTEMS_CASE_INVALID, "apportionment needs unique groups and positive total weight"
        )
    if order and set(order) != weights.keys():
        raise OcError(R.SYSTEMS_CASE_INVALID, "the tie order must list every group")
    parts = quota_parts(weights, seats)
    if method == "LARGEST_REMAINDER":
        partial, steps, tied = _split_remainders(parts, seats, order)
    else:
        partial, steps, tied = _highest_averages(weights, seats, order, method)

    total = sum(weights.values())
    representation = []
    if not tied:
        for name, weight in weights.items():
            share, seat_share = Fraction(weight, total), Fraction(partial[name], seats)
            floor, remainder = parts[name]
            representation.append(
                {
                    "group": name,
                    "weight_share": str(share),
                    "seat_share": str(seat_share),
                    "share_gap": str(seat_share - share),
                    "quota": str(share * seats),
                    "within_quota": floor <= partial[name] <= floor + bool(remainder),
                }
            )
    return {
        "schema_version": "1.0",
        "case_digest": digest_object("systems.apportionment_case", case),
        "status": "NO_DECISION" if tied else "ALLOCATED",
        "scope": case["scope"],
        "method": method,
        "seats": seats,
        "tie_order": order,
        "allocation": None if tied else partial,
        "partial_allocation": partial if tied else None,
        "unassigned_seats": seats - sum(partial.values()),
        "unresolved_tie": tied,
        "reason_codes": [R.SYSTEMS_TIE_RULE_MISSING.value] if tied else [],
        "steps": steps,
        "representation": representation,
    }


def compare_houses(before: Any, after: Any) -> dict[str, Any]:
    """A paired change in house size under a fixed rule and input population."""
    left, right = allocate(before), allocate(after)
    same_basis = (
        left["method"] == right["method"]
        and left["scope"] == right["scope"]
        and left["tie_order"] == right["tie_order"]
        and {row["group"]: row["weight"] for row in before["groups"]}
        == {row["group"]: row["weight"] for row in after["groups"]}
    )
    if not same_basis or left["seats"] >= right["seats"]:
        return {
            "status": "NO_DECISION",
            "reason": "HOUSE_COMPARISON_SCOPE_MISMATCH",
            "before": left,
            "after": right,
        }
    if left["allocation"] is None or right["allocation"] is None:
        return {
            "status": "NO_DECISION",
            "reason": R.SYSTEMS_TIE_RULE_MISSING.value,
            "before": left,
            "after": right,
        }
    losses = sorted(
        name for name, seats in left["allocation"].items() if right["allocation"][name] < seats
    )
    return {
        "status": "HOUSE_LOSS_OBSERVED" if losses else "NO_HOUSE_LOSS_IN_PAIR",
        "groups_losing_seats": losses,
        "before": left,
        "after": right,
    }
