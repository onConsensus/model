"""Builds the synthetic systems fixtures. Every name and number is invented.

Run `python tests/systems/cases.py` to rewrite the committed files; a test
fails if they differ from what this file builds.
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import oc_testing
from oc.claims.graph import new_graph
from oc.core.canonical import digest_bytes, digest_object, pretty
from oc.core.paths import line_span
from oc.systems.catalog import Catalog
from oc.systems.claims import card_export
from oc.systems.evidence import Register
from oc.systems.graph import extend

SOURCE = b"""# Invented protocol handbook

This file is a synthetic fixture. It describes no real protocol or body.
Members of the lantern protocol stop when they fail.
Its logs stay consistent whatever the delay.
It makes progress once messages arrive within an unknown bound.
Members are fixed. Any majority may decide.
The garden council adopts a proposal by plurality.
Rule version one applied until the end of March.
Rule version two has applied since the first of April.
"""

MINUTES = b"""# Invented garden council minutes

The council proposed the planting plan on March 20, 2026.
The council adopted the plan on April 1, 2026.
Ten of twelve eligible gardeners participated.
"""


def cite(start: int, end: int | None = None, *, minutes: bool = False) -> dict[str, Any]:
    span = line_span(MINUTES if minutes else SOURCE, start, end or start)
    return {
        "source_id": "src.minutes" if minutes else "src.handbook",
        "locator": {
            "start_line": start,
            "end_line": end or start,
            "span_digest": digest_bytes(span),
        },
    }


def fact(statement: str, line: int, *values: str) -> dict[str, Any]:
    return {"values": list(values), "statement": statement, "citations": [cite(line)], "gap": None}


def gap(detail: str = "The handbook does not state it.") -> dict[str, Any]:
    return {
        "values": [],
        "statement": None,
        "citations": [],
        "gap": {"code": "SYSTEMS_NOT_RECORDED", "detail": detail},
    }


def evidence() -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "register_version": "synthetic.1",
        "sources": [
            {
                "source": {
                    "source_id": "src.handbook",
                    "project": "onconsensus",
                    "kind": "repository_file",
                    "repository": "onConsensus/synthetic",
                    "revision": "fixture:systems-v1",
                    "path": "handbook.md",
                    "digest": digest_bytes(SOURCE),
                    "sensitivity": "public",
                },
                "title": "Invented protocol handbook",
                "edition": "synthetic",
                "role": "PRIMARY",
            },
            {
                "source": {
                    "source_id": "src.minutes",
                    "project": "onconsensus",
                    "kind": "repository_file",
                    "repository": "onConsensus/synthetic",
                    "revision": "fixture:systems-v1",
                    "path": "minutes.md",
                    "digest": digest_bytes(MINUTES),
                    "sensitivity": "public",
                },
                "title": "Invented garden council minutes",
                "edition": "synthetic",
                "role": "EVIDENCE",
            },
        ],
        "works": [],
    }


def protocol(card_id: str, **changes: Any) -> dict[str, Any]:
    names = (
        "problem fault_model safety_timing progress_timing membership quorum adversary safety "
        "progress finality cost failure_boundary recovery"
    ).split()
    facets = {name: gap() for name in names}
    facets |= {
        "fault_model": fact("Members stop when they fail.", 4, "CRASH"),
        "safety_timing": fact("Consistency does not depend on delay.", 5, "ASYNCHRONOUS"),
        "safety": fact("Logs stay consistent.", 5),
        "progress_timing": fact("An unknown delay bound must hold.", 6, "PARTIAL_SYNCHRONY"),
        "progress": fact("Progress follows once messages are timely.", 6),
        "membership": fact("Members are fixed.", 7, "FIXED"),
        "quorum": fact("Any majority may decide.", 7, "MAJORITY"),
    }
    return {
        "card_id": card_id,
        "card_version": 1,
        "kind": "protocol",
        "node_id": "agreement",
        "name": f"Invented protocol {card_id}",
        "subject_version": "synthetic",
        "works": [],
        "facets": facets | changes,
    }


def catalog() -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "catalog_version": "synthetic.1",
        "taxonomy": [{"node_id": "agreement", "parent": None, "label": "Agreement"}],
        "cards": [
            protocol("lantern"),
            protocol("beacon", progress_timing=gap("The handbook gives no timing assumption.")),
        ],
        "distinctions": [],
        "observations": [],
        "implementations": [
            {
                "implementation_id": "impl.lantern",
                "name": "Invented lantern library",
                "mechanism": "lantern",
                "citations": [cite(4)],
                "documented": {"quorum": fact("Any majority may decide.", 7, "MAJORITY")},
                "conformance": "NOT_ASSESSED",
            }
        ],
    }


def case(case_id: str, method: str = "PLURALITY", **changes: Any) -> dict[str, Any]:
    rule = {
        "rule_id": "garden-rule",
        "rule_version": "1",
        "method": method,
        "tie_rule": None,
        "tie_order": [],
        "quota": None,
        "minimum_affirmative": None,
        "seats": None,
        "participation_quorum": None,
    }
    document: dict[str, Any] = {
        "schema_version": "1.0",
        "case_id": case_id,
        "synthetic": True,
        "scope": {
            "question": "Which plant goes in the invented garden?",
            "population": "Twelve invented gardeners",
            "period": "One invented meeting",
        },
        "rule": rule,
        "options": ["apple", "birch", "cedar"],
        "eligible": 12,
        "ballots": [],
        "members": [],
    }
    rule.update(changes.pop("rule", {}))
    return document | changes


def ballots(*groups: tuple[int, str]) -> list[dict[str, Any]]:
    return [{"count": number, "ranking": ranking.split()} for number, ranking in groups]


def members(*groups: tuple[str, int, str]) -> list[dict[str, Any]]:
    return [{"member_id": name, "weight": w, "position": p} for name, w, p in groups]


def cases() -> dict[str, dict[str, Any]]:
    tie = ballots((4, "apple"), (4, "birch"), (2, "cedar"))
    return {
        # Two plants tie for first place.
        "tie-without-rule": case("tie-without-rule", ballots=tie),
        "tie-with-order": case(
            "tie-with-order",
            ballots=tie,
            rule={"tie_rule": "DECLARED_ORDER", "tie_order": ["birch", "apple", "cedar"]},
        ),
        # Who leaves first decides who wins, and the rule does not say.
        "runoff-elimination-tie": case(
            "runoff-elimination-tie",
            "INSTANT_RUNOFF",
            ballots=ballots((5, "apple"), (3, "birch cedar"), (3, "cedar apple")),
        ),
        "council-minimum": case(
            "council-minimum",
            "WEIGHTED_THRESHOLD",
            options=["proposal"],
            eligible=4,
            rule={"quota": 9, "minimum_affirmative": 3},
            members=members(
                ("north", 5, "AFFIRMATIVE"),
                ("south", 4, "AFFIRMATIVE"),
                ("east", 1, "ABSTAIN"),
                ("west", 1, "ABSENT"),
            ),
        ),
        "seat-remainder-tie": case(
            "seat-remainder-tie",
            "LARGEST_REMAINDER",
            rule={"seats": 2},
            ballots=ballots((4, "apple"), (4, "birch"), (4, "cedar")),
        ),
    }


def process() -> dict[str, Any]:
    def reading(name: str, holder: str, value: str) -> dict[str, Any]:
        return {
            "interpretation_id": name,
            "holder": holder,
            "provision": "quorum-clause",
            "reading": value,
            "statement": f"{holder} reads the clause this way.",
            "citations": [cite(8)],
        }

    return {
        "schema_version": "1.0",
        "record_id": "garden-decision",
        "synthetic": True,
        "scope": case("unused")["scope"],
        "authority": fact("The garden council decides by plurality.", 8, "COUNCIL"),
        "delegation": gap(),
        "minority_protection": gap(),
        "appeal": gap("The handbook names no body that hears appeals."),
        "legitimacy": gap("Nothing recorded shows whether members accept the result."),
        "rule_versions": [
            {
                "rule_version": "one",
                "in_force_from": "2026-01-01T00:00:00Z",
                "in_force_until": "2026-04-01T00:00:00Z",
                "citations": [cite(9)],
            },
            {
                "rule_version": "two",
                "in_force_from": "2026-04-01T00:00:00Z",
                "in_force_until": None,
                "citations": [cite(10)],
            },
        ],
        "decided_at": "2026-04-01T00:00:00Z",
        "stages": [
            {
                "stage": "PROPOSED",
                "at": "2026-03-20T00:00:00Z",
                "citations": [cite(3, minutes=True)],
            },
            {
                "stage": "ADOPTED",
                "at": "2026-04-01T00:00:00Z",
                "citations": [cite(4, minutes=True)],
            },
            {"stage": "IMPLEMENTED", "at": "2026-05-01T00:00:00Z", "citations": []},
        ],
        "participation": {"participated": 10, "eligible": 12, "citations": [cite(5, minutes=True)]},
        "interpretations": [
            reading("reading-a", "Invented reader A", "abstentions-count"),
            reading("reading-b", "Invented reader B", "abstentions-do-not-count"),
        ],
    }


def changed_catalog() -> dict[str, Any]:
    """Later, one assumption reads differently and one guarantee lost its source."""
    document = catalog()
    facets = document["cards"][0]["facets"]
    facets["quorum"] = fact("Two thirds must decide.", 7, "BYZANTINE_TWO_THIRDS")
    facets["progress"] = gap("The passage was withdrawn.")
    return document


def comparison_query(*facets: str) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "catalog_digest": digest_object("systems.catalog", catalog()),
        "evidence_digest": digest_object("systems.evidence", evidence()),
        "left": "lantern",
        "right": "beacon",
        "required_facets": list(facets),
    }


T0, T1, FAR = "2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z", "2027-01-01T00:00:00Z"


def graphs() -> dict[str, dict[str, Any]]:
    """The invented catalog as claims, and the same graph after the change."""
    register = Register(evidence())
    first, _ = extend(new_graph(), card_export(Catalog(catalog(), register), "systems"), T0, FAR)
    later = card_export(Catalog(changed_catalog(), register), "systems")
    second, report = extend(first, later, T1, FAR)
    return {"claims": first, "claims-changed": second, "claims-changed-report": report}


def committed() -> dict[str, bytes]:
    stale = copy.deepcopy(process())
    stale["record_id"] = "garden-decision-stale"
    stale["rule_versions"] = stale["rule_versions"][:1]
    disputed = process()
    disputed["record_id"] = "garden-decision-conflicting-date"
    disputed["decided_at"] = "2026-02-01T00:00:00Z"
    disputed["stages"].append({"stage": "ADOPTED", "at": disputed["decided_at"], "citations": []})
    matching = comparison_query("fault_model", "membership")
    documents = {
        "evidence.json": evidence(),
        "catalog.json": catalog(),
        "process.json": process(),
        "process-stale-rule.json": stale,
        "process-conflicting-date.json": disputed,
        "compare-matching.json": matching,
        "compare-unknown-timing.json": comparison_query("fault_model", "progress_timing"),
        "compare-stale.json": matching | {"catalog_digest": "sha256:" + "0" * 64},
    } | {f"case-{name}.json": document for name, document in cases().items()}
    documents |= {f"{name}.json": document for name, document in graphs().items()}
    from systems.governance_cases import committed as governance_fixtures

    return (
        governance_fixtures()
        | {"handbook.md": SOURCE, "minutes.md": MINUTES}
        | {n: pretty(d).encode() for n, d in documents.items()}
    )


if __name__ == "__main__":
    oc_testing.write_tree(oc_testing.FIXTURES / "systems", committed())
