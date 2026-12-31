"""Resolve a supplied delegation snapshot with explicit cycle and abstention treatment."""

from __future__ import annotations

from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import check_version
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.systems.reasons import SystemsReason as R


def _terminal(
    start: str,
    electors: dict[str, Any],
    transitive: bool,
) -> tuple[str | None, str, list[str]]:
    path: list[str] = []
    current = start
    while current not in path:
        path.append(current)
        row = electors[current]
        if row["choice"] is not None:
            return row["choice"], "COUNTED", path
        peer = row["delegate"]
        if peer is None:
            return None, "NO_BALLOT_AT_TERMINUS", path
        if not transitive and len(path) == 2:
            return None, "TRANSITIVE_DELEGATION_DISABLED", path
        current = peer
    return None, "DELEGATION_CYCLE", [*path, current]


def resolve(case: Any) -> dict[str, Any]:
    check_version(case)
    validate(case, "v1/systems/delegation_case.schema.json")
    electors = {row["elector"]: row for row in case["electors"]}
    if len(electors) != len(case["electors"]):
        raise OcError(R.SYSTEMS_CASE_INVALID, "duplicate elector")
    options = dict.fromkeys(sorted(case["options"]), 0)
    for row in electors.values():
        choice, peer = row["choice"], row["delegate"]
        if choice is not None and (choice not in options or peer is not None):
            raise OcError(R.SYSTEMS_CASE_INVALID, "a direct vote cannot also delegate")
        if peer is not None and peer not in electors:
            raise OcError(R.SYSTEMS_CASE_INVALID, "delegate is outside the declared electorate")
    rows = []
    uncounted = 0
    for name in sorted(electors):
        choice, state, path = _terminal(name, electors, case["mode"] == "TRANSITIVE")
        weight = electors[name]["weight"]
        if choice is None:
            uncounted += weight
        else:
            options[choice] += weight
        rows.append(
            {"elector": name, "resolution": state, "path": path, "choice": choice, "weight": weight}
        )
    return {
        "schema_version": "1.0",
        "case_digest": digest_object("systems.delegation_case", case),
        "scope": case["scope"],
        "mode": case["mode"],
        "counted_weight_by_option": options,
        "unresolved_or_abstained_weight": uncounted,
        "electors": rows,
        "scope_limit": "Delegation resolution for this snapshot. No adoption threshold is applied.",
    }
