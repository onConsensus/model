"""Exhaustive reasoning for small, public synthetic payoff and mechanism tables."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from itertools import product
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import check_version
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.systems.reasons import SystemsReason as R

MAX_PROFILES = 4096


def _space(players: list[dict[str, Any]], field: str) -> tuple[tuple[str, ...], ...]:
    size = 1
    for player in players:
        size *= len(player[field])
    if size > MAX_PROFILES:
        raise OcError(R.SYSTEMS_TOO_LARGE, "too many profiles for the bounded game model")
    if len({player["player"] for player in players}) != len(players):
        raise OcError(R.SYSTEMS_CASE_INVALID, "player identities must be unique")
    return tuple(product(*(sorted(player[field]) for player in players)))


def _table(
    rows: Iterable[dict[str, Any]],
    space: tuple[tuple[str, ...], ...],
    index: str,
    value: str,
) -> dict[tuple[str, ...], Any]:
    table = {}
    for row in rows:
        key = tuple(row[index])
        if key in table:
            raise OcError(R.SYSTEMS_CASE_INVALID, "a game profile appears twice")
        table[key] = row[value]
    if table.keys() != set(space):
        raise OcError(R.SYSTEMS_CASE_INVALID, "the table must cover exactly the bounded profiles")
    return table


def _deviations(
    profile: tuple[str, ...],
    players: list[dict[str, Any]],
    field: str,
) -> Iterator[tuple[int, tuple[str, ...]]]:
    for at, player in enumerate(players):
        for changed in sorted(player[field]):
            if changed != profile[at]:
                yield at, (*profile[:at], changed, *profile[at + 1 :])


def equilibrium(case: Any) -> dict[str, Any]:
    check_version(case)
    validate(case, "v1/systems/normal_form_game.schema.json")
    players = case["players"]
    profiles = _space(players, "actions")
    payoffs = _table(case["payoffs"], profiles, "actions", "utilities")
    if any(len(values) != len(players) for values in payoffs.values()):
        raise OcError(R.SYSTEMS_CASE_INVALID, "each payoff row needs one utility per player")
    solutions = []
    deviations = 0
    for profile in profiles:
        stable = True
        for index, changed in _deviations(profile, players, "actions"):
            deviations += 1
            if payoffs[changed][index] > payoffs[profile][index]:
                stable = False
        if stable:
            solutions.append({"actions": list(profile), "utilities": payoffs[profile]})
    return {
        "schema_version": "1.0",
        "case_digest": digest_object("systems.normal_form_game", case),
        "status": "PURE_EQUILIBRIA_FOUND" if solutions else "NO_PURE_EQUILIBRIUM",
        "scope": case["scope"],
        "players": [player["player"] for player in players],
        "profiles_checked": len(profiles),
        "unilateral_deviations_checked": deviations,
        "pure_equilibria": solutions,
        "limits": "Pure actions and declared utilities. Mixed strategies remain unresolved.",
    }


def incentive_check(case: Any) -> dict[str, Any]:
    """Check all reports against true-type utilities over outcomes."""
    check_version(case)
    validate(case, "v1/systems/direct_mechanism.schema.json")
    players = case["players"]
    profiles = _space(players, "types")
    outcomes = set(case["outcomes"])
    table = _table(case["rule"], profiles, "reports", "outcome")
    if not set(table.values()) <= outcomes:
        raise OcError(R.SYSTEMS_CASE_INVALID, "the rule selects an unknown outcome")
    utilities = []
    for player in players:
        by_type = {}
        for row in player["utilities"]:
            if row["type"] in by_type or set(row["outcomes"]) != outcomes:
                raise OcError(
                    R.SYSTEMS_CASE_INVALID, "each true type needs utilities for every outcome"
                )
            by_type[row["type"]] = row["outcomes"]
        if by_type.keys() != set(player["types"]):
            raise OcError(R.SYSTEMS_CASE_INVALID, "utilities must cover exactly the declared types")
        utilities.append(by_type)
    failures = 0
    first = None
    deviations = 0
    for truthful in profiles:
        for index, reported in _deviations(truthful, players, "types"):
            deviations += 1
            payoff = utilities[index][truthful[index]]
            original, alternative = table[truthful], table[reported]
            if payoff[alternative] > payoff[original]:
                failures += 1
                if first is None:
                    first = {
                        "player": players[index]["player"],
                        "truthful_profile": list(truthful),
                        "changed_reports": list(reported),
                        "truthful_outcome": original,
                        "deviation_outcome": alternative,
                        "gain": payoff[alternative] - payoff[original],
                    }
    return {
        "schema_version": "1.0",
        "case_digest": digest_object("systems.direct_mechanism", case),
        "scope": case["scope"],
        "status": "PROFITABLE_DEVIATION" if failures else "HOLDS_IN_TABLE",
        "report_profiles_checked": len(profiles),
        "deviations_checked": deviations,
        "profitable_deviations": failures,
        "first_witness": first,
        "limits": "Unilateral reports in this finite type and utility model.",
    }
