"""Public synthetic governance cases with independently calculable answers."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from oc.core.canonical import canonical_bytes, digest_bytes, pretty
from oc.core.paths import line_span
from systems import cases

SCOPE = {
    "question": "Compare rules in an invented council.",
    "population": "Invented members and groups",
    "period": "One invented decision cycle",
}
BASE: dict[str, Any] = {"schema_version": "1.0", "synthetic": True, "scope": SCOPE}


def seats(house: int, method: str = "LARGEST_REMAINDER") -> dict[str, Any]:
    return BASE | {
        "case_id": f"seats-{house}",
        "seats": house,
        "method": method,
        "groups": [
            {"group": name, "weight": weight}
            for name, weight in (("apple", 5), ("birch", 3), ("cedar", 1))
        ],
        "tie_order": ["apple", "birch", "cedar"],
    }


def approval() -> dict[str, Any]:
    return cases.case(
        "approval-count",
        "APPROVAL",
        eligible=10,
        ballots=[
            {"count": 4, "approvals": ["apple", "birch"]},
            {"count": 3, "approvals": ["birch", "cedar"]},
            {"count": 2, "approvals": ["cedar"]},
            {"count": 1, "approvals": []},
        ],
    )


def threshold(base: str = "ELIGIBLE") -> dict[str, Any]:
    return cases.case(
        "threshold-denominator",
        "BALLOT_THRESHOLD",
        options=["yes", "no"],
        eligible=12,
        rule={
            "threshold": {
                "affirmative": "yes",
                "base": base,
                "operator": "AT_LEAST",
                "numerator": 2,
                "denominator": 3,
            }
        },
        ballots=cases.ballots((6, "yes"), (3, "no"), (1, "")),
    )


def large_runoff() -> dict[str, Any]:
    names = list("abcdefgh")
    return cases.case(
        "full-round-ties",
        "INSTANT_RUNOFF",
        options=names,
        eligible=len(names),
        rule={"tie_rule": "DECLARED_ORDER", "tie_order": names},
        ballots=cases.ballots(*((1, name) for name in names)),
    )


def cycle() -> dict[str, Any]:
    return cases.case(
        "pairwise-cycle",
        "INSTANT_RUNOFF",
        eligible=3,
        ballots=cases.ballots(
            (1, "apple birch cedar"),
            (1, "birch cedar apple"),
            (1, "cedar apple birch"),
        ),
    )


def game() -> dict[str, Any]:
    return BASE | {
        "case_id": "public-goods-dilemma",
        "players": [{"player": p, "actions": ["contribute", "withhold"]} for p in ("ivy", "oak")],
        "payoffs": [
            {"actions": list(a), "utilities": list(u)}
            for a, u in (
                (("contribute", "contribute"), (3, 3)),
                (("contribute", "withhold"), (0, 4)),
                (("withhold", "contribute"), (4, 0)),
                (("withhold", "withhold"), (1, 1)),
            )
        ],
    }


def mechanism() -> dict[str, Any]:
    return BASE | {
        "case_id": "type-reporting",
        "players": [
            {
                "player": "ivy",
                "types": ["low", "high"],
                "utilities": [
                    {"type": "low", "outcomes": {"hold": 0, "permit": 1}},
                    {"type": "high", "outcomes": {"hold": 0, "permit": 2}},
                ],
            }
        ],
        "outcomes": ["hold", "permit"],
        "rule": [
            {"reports": ["low"], "outcome": "hold"},
            {"reports": ["high"], "outcome": "permit"},
        ],
    }


def delegated() -> dict[str, Any]:
    return BASE | {
        "case_id": "delegation-cycle",
        "mode": "TRANSITIVE",
        "options": ["apple", "birch"],
        "electors": [
            {"elector": "a", "weight": 2, "choice": None, "delegate": "b"},
            {"elector": "b", "weight": 3, "choice": None, "delegate": "a"},
            {"elector": "c", "weight": 4, "choice": None, "delegate": "d"},
            {"elector": "d", "weight": 5, "choice": None, "delegate": "e"},
            {"elector": "e", "weight": 1, "choice": "apple", "delegate": None},
        ],
    }


def draw() -> dict[str, Any]:
    return BASE | {
        "case_id": "sampling-probabilities",
        "seats": 2,
        "groups": [
            {"group": "small", "eligible": 2},
            {"group": "large", "eligible": 3},
        ],
    }


def witnessed_records(**changes: str) -> tuple[dict[str, Any], dict[str, Any], bytes]:
    authored = cases.process()
    scope = {"schema_version": "1.0", "record_id": authored["record_id"], "rule_version": "two"}
    data = (
        b"\n".join(
            canonical_bytes(row)
            for row in (
                scope | {"kind": "ADOPTION", "adopted_at": "2026-04-01T00:00:00Z"} | changes,
                scope
                | {
                    "kind": "RULE_VERSION",
                    "in_force_from": "2026-04-01T00:00:00Z",
                    "in_force_until": None,
                },
            )
        )
        + b"\n"
    )
    register = cases.evidence()
    entry = deepcopy(register["sources"][1])
    entry["source"].update(
        source_id="src.attested", path="attestations.jsonl", digest=digest_bytes(data)
    )
    entry["title"] = "Invented structured council attestations"
    register["sources"].append(entry)
    for index, row in ((1, authored["stages"][1]), (2, authored["rule_versions"][1])):
        row["citations"] = [
            {
                "source_id": "src.attested",
                "locator": {
                    "start_line": index,
                    "end_line": index,
                    "span_digest": digest_bytes(line_span(data, index, index)),
                },
            }
        ]
    return authored, register, data


EXERCISES = [
    {
        "case_id": "approval-turnout-denominator",
        "command": ["count", "approval.json"],
        "path": ["shares", "winner_percent_of_all_ballots"],
        "expected": "70.00",
    },
    {
        "case_id": "eligible-supermajority",
        "command": ["count", "threshold.json"],
        "path": ["result"],
        "expected": ["not-adopted"],
    },
    {
        "case_id": "continuing-supermajority",
        "command": ["count", "threshold-valid.json"],
        "path": ["result"],
        "expected": ["adopted"],
    },
    {
        "case_id": "house-expansion",
        "command": ["apportion", "seats-4.json", "--compare", "seats-5.json"],
        "path": ["groups_losing_seats"],
        "expected": ["cedar"],
    },
    {
        "case_id": "majority-cycles",
        "command": ["pairwise", "cycle.json"],
        "path": ["strict_majority_cycle"],
        "expected": ["apple", "birch", "cedar", "apple"],
    },
    {
        "case_id": "individually-stable-collectively-worse",
        "command": ["game", "game.json"],
        "path": ["pure_equilibria", 0, "actions"],
        "expected": ["withhold", "withhold"],
    },
    {
        "case_id": "profitable-type-report",
        "command": ["incentives", "mechanism.json"],
        "path": ["first_witness", "gain"],
        "expected": 1,
    },
    {
        "case_id": "cyclic-delegation",
        "command": ["delegation", "delegated.json"],
        "path": ["unresolved_or_abstained_weight"],
        "expected": 5,
    },
    {
        "case_id": "uniform-draw-group-risk",
        "command": ["sortition", "draw.json"],
        "path": ["representation", 1, "no_seat_probability"],
        "expected": "3/10",
    },
]


def committed() -> dict[str, bytes]:
    authored, register, structured = witnessed_records()
    documents = {
        "seats-4.json": seats(4),
        "seats-5.json": seats(5),
        "approval.json": approval(),
        "threshold.json": threshold(),
        "threshold-valid.json": threshold("VALID_BALLOTS"),
        "runoff.json": large_runoff(),
        "cycle.json": cycle(),
        "game.json": game(),
        "mechanism.json": mechanism(),
        "delegated.json": delegated(),
        "draw.json": draw(),
        "process.json": authored,
        "evidence.json": register,
        "exercises.json": {"schema_version": "1.0", "synthetic": True, "cases": EXERCISES},
    }
    return {f"governance/{name}": pretty(doc).encode() for name, doc in documents.items()} | {
        "governance/sources/onConsensus/synthetic/attestations.jsonl": structured,
    }
