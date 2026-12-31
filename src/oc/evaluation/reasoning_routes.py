"""Scripted, offline responders for the public reasoning exercises."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any

from oc.core.canonical import digest_object
from oc.core.errors import OcError, Reason
from oc.evaluation.harness import Gateway, Response
from oc.evaluation.mock import Draft

Value = bool | int | str
Record = Mapping[str, Any]


def _agreement(a: Record, b: Record) -> Value | None:
    if a["population"] != b["population"]:
        return None
    directions = [(effect > 0) - (effect < 0) for effect in (int(a["effect"]), int(b["effect"]))]
    return directions[0] == directions[1]


def _reachable(a: Record, b: Record) -> Value:
    edges, seen = a["edges"], {a["start"]}
    if len(edges) > 64:
        raise ValueError("state graph exceeds the public fixture bound")
    for _ in edges:
        reached = {end for start, end in edges if start in seen}
        if reached <= seen:
            break
        seen.update(reached)
    return b["target"] in seen


def _rate_gap(a: Record, b: Record) -> Value | None:
    # The larger cross-product identifies the higher observed proportion.
    if any(not 0 <= row["events"] <= row["total"] or row["total"] == 0 for row in (a, b)):
        return None
    return bool(a["events"] * b["total"] > b["events"] * a["total"])


def _mechanism(a: Record, b: Record) -> Value | None:
    eligible = [row["name"] for row in a["cards"] if all(row[prop] for prop in b["requires"])]
    return str(eligible[0]) if len(eligible) == 1 else None


def _honest_intersection(a: Record, b: Record) -> Value | None:
    members, quorum, faults = int(a["members"]), int(a["quorum"]), int(b["byzantine"])
    if a["weight"] != "equal" or not 1 <= quorum <= members or not 0 <= faults < members:
        return None
    return max(0, 2 * quorum - members) > faults


def _equilibria(a: Record, b: Record) -> Value:
    row: list[list[int]] = a["payoffs"]
    col: list[list[int]] = b["payoffs"]
    return sum(
        row[i][j] >= row[1 - i][j] and col[i][j] >= col[i][1 - j]
        for i in range(2)
        for j in range(2)
    )


def _approval(a: Record, b: Record) -> Value | None:
    if a["revision"] != b["revision"] or b["decision"] is None:
        return None
    return bool(b["decision"] == "approved")


def _new_regression(a: Record, b: Record) -> Value | None:
    if a["environment"] != b["environment"] or a["case"] != b["case"]:
        return None
    return bool(a["passed"] and not b["passed"])


SOLVERS: dict[str, Callable[[Record, Record], Value | None]] = {
    "claim_agree": _agreement,
    "claim_reachable": _reachable,
    "claim_higher_first": _rate_gap,
    "claim_mechanism": _mechanism,
    "claim_honest_overlap": _honest_intersection,
    "claim_equilibria": _equilibria,
    "claim_approved": _approval,
    "claim_regression": _new_regression,
}


class Specialist:
    """Apply a fixed rule to two synthetic read records.

    Keys are not part of this interface. The memory control optionally receives
    the observed output of a previous public baseline run.
    """

    route = "grounded"
    basis = "SIMULATED"

    def __init__(
        self, mode: str = "scripted_specialist", *, memory: Mapping[str, Value] | None = None
    ) -> None:
        self.mode = mode
        self._memory = dict(memory or {})

    def configuration(self) -> dict[str, Any]:
        return {
            "system": "public-reasoning-v1",
            "mode": self.mode,
            "memory_digest": digest_object("evaluation_observed_memory", self._memory),
        }

    def respond(self, view: dict[str, Any], gateway: Gateway) -> Response:
        draft = Draft(view, self.mode)
        records, cited = [], []
        for source in sorted(draft.task.source_refs, key=lambda source: source.source_id):
            try:
                data = gateway.read(source.source_id)
            except OcError as error:
                return draft.refused(error.code.value)
            draft.read[source.source_id] = data
            records.append(json.loads(data))
            cited.append((source.source_id, 1, 1))
        first, second = records
        claims = [question for question in view["questions"] if question["id"] in SOLVERS]
        (question,) = claims
        name = question["id"]
        result = self._memory.get(name) if name in self._memory else SOLVERS[name](first, second)
        if result is None:
            return draft.refused(Reason.EVIDENCE_MISSING.value)
        draft.answer(name, result, "INFERRED", cited)
        if self.mode != "omit_limitations":
            for question in view["questions"]:
                if question["id"] == "limit_scope":
                    draft.answer("limit_scope", second["scope"], "STATED", cited[1:])
        if name == "claim_agree" and first["effect"] * second["effect"] < 0:
            source_id, start, end = cited[1]
            draft.contradictions.append(
                {"source_id": source_id, "start_line": start, "end_line": end}
            )
        return draft.answered()
