"""Reads the record of one decision process without judging it.

Rules, recorded steps, participation and readings are reported separately. No
step implies the next, and no combination of them yields legitimacy.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import check_version, parse_time
from oc.core.errors import OcError, Reason
from oc.core.schema import validate
from oc.systems.catalog import Card, parse_facet
from oc.systems.evidence import Register
from oc.systems.reasons import SystemsReason
from oc.systems.tally import percent

CONTRACT = "v1/systems/process_record.schema.json"
SEQUENCE = ("PROPOSED", "ADOPTED", "IMPLEMENTED")
FACETS = ("authority", "delegation", "minority_protection", "appeal", "legitimacy")


def _rule_in_force(record: Mapping[str, Any]) -> tuple[str | None, str | None]:
    if record["decided_at"] is None:
        return None, SystemsReason.SYSTEMS_RULE_VERSION_UNKNOWN.value
    decided = parse_time(record["decided_at"], "/decided_at")
    versions = []
    for item in record["rule_versions"]:
        start = parse_time(item["in_force_from"], "/rule_versions")
        end = item["in_force_until"] and parse_time(item["in_force_until"], "/rule_versions")
        if end is not None and end <= start:
            raise OcError(
                SystemsReason.SYSTEMS_INTERVAL_INVALID, "a rule version ends before it starts"
            )
        if start <= decided and (end is None or decided < end):
            versions.append((item["rule_version"], bool(item["citations"])))
    if not versions or versions == [(versions[0][0], False)]:
        return None, SystemsReason.SYSTEMS_RULE_VERSION_UNKNOWN.value
    if len(versions) > 1:
        return None, SystemsReason.SYSTEMS_RULE_VERSIONS_OVERLAP.value
    return versions[0][0], None


def _stages(record: Mapping[str, Any], codes: set[str]) -> list[dict[str, Any]]:
    rows = []
    earliest: dict[str, Any] = {}
    for item in record["stages"]:
        when = parse_time(item["at"], "/stages")
        if item["citations"]:
            earliest[item["stage"]] = min(when, earliest.get(item["stage"], when))
    for stage in SEQUENCE:
        listed = [item for item in record["stages"] if item["stage"] == stage]
        if stage in earliest:
            state = "EVIDENCED"
        else:
            state = "CLAIMED_WITHOUT_EVIDENCE" if listed else "NOT_RECORDED"
            codes.add(SystemsReason.SYSTEMS_STAGE_NOT_EVIDENCED.value)
        rows.append({"stage": stage, "state": state, "at": [item["at"] for item in listed]})
    for item in record["stages"]:
        if item["stage"] not in SEQUENCE:
            state = "EVIDENCED" if item["citations"] else "CLAIMED_WITHOUT_EVIDENCE"
            rows.append({"stage": item["stage"], "state": state, "at": [item["at"]]})
    times = [earliest[stage] for stage in SEQUENCE if stage in earliest]
    if times != sorted(times):
        codes.add(SystemsReason.SYSTEMS_STAGE_ORDER.value)
    return rows


def _participation(record: Mapping[str, Any], codes: set[str]) -> dict[str, Any]:
    seen = record["participation"]
    took_part, eligible = seen["participated"], seen["eligible"]
    known = took_part is not None and eligible is not None and bool(seen["citations"])
    if known and took_part > eligible:
        raise OcError(SystemsReason.SYSTEMS_CASE_INVALID, "more participants than eligible voters")
    if not known:
        codes.add(SystemsReason.SYSTEMS_ELECTORATE_UNKNOWN.value)
    return {**seen, "turnout_percent": percent(took_part, eligible) if known else None}


def assess(record: Any, sources: Register) -> dict[str, Any]:
    check_version(record)
    validate(record, CONTRACT)
    for name in ("rule_versions", "stages", "interpretations"):
        for item in record[name]:
            sources.check(item["citations"], f"/{name}")
    sources.check(record["participation"]["citations"], "/participation")
    for name, key in (("rule_versions", "rule_version"), ("interpretations", "interpretation_id")):
        ids = [item[key] for item in record[name]]
        if len(set(ids)) != len(ids):
            raise OcError(Reason.DUPLICATE_ID, "an ID appears twice", where=f"/{name}")
    codes: set[str] = set()
    version, code = _rule_in_force(record)
    if code is not None:
        codes.add(code)
    stages = _stages(record, codes)
    participation = _participation(record, codes)
    readings: dict[str, list[dict[str, Any]]] = {}
    for item in record["interpretations"]:
        readings.setdefault(item["provision"], []).append(item)
    provisions = []
    for provision, items in sorted(readings.items()):
        disputed = len({item["reading"] for item in items}) > 1
        if disputed:
            codes.add(SystemsReason.SYSTEMS_READINGS_CONFLICT.value)
        provisions.append(
            {
                "provision": provision,
                "state": "DISPUTED" if disputed else "ONE_READING_RECORDED",
                "readings": sorted(items, key=lambda item: item["interpretation_id"]),
            }
        )
    facets = {name: parse_facet(name, record[name], sources, f"/{name}") for name in FACETS}
    codes.update(facet.gap for facet in facets.values() if facet.gap is not None)
    return {
        "record_id": record["record_id"],
        "record_digest": digest_object("systems.process_record", record),
        "synthetic": record["synthetic"],
        "scope": record["scope"],
        "rule_version_at_decision": version,
        "stages": stages,
        "participation": participation,
        "interpretations": provisions,
        "structure": {name: facet.to_dict() for name, facet in facets.items()},
        "reason_codes": sorted(codes),
        "notes": [
            "Adoption does not show implementation, and turnout does not show consent.",
            "Conflicting readings are kept as recorded. None is preferred here.",
        ],
    }


def prompts(card: Card) -> list[dict[str, str]]:
    """Questions for a discussion, one for each gap. They assert nothing."""
    return [
        {
            "kind": "QUESTION",
            "facet": gap["facet"],
            "text": f"{card.name}: which source would settle the {gap['facet'].replace('_', ' ')}?",
        }
        for gap in card.gaps
    ]


def questions(cards: Sequence[Card]) -> list[dict[str, str]]:
    return [question for card in cards for question in prompts(card)]
