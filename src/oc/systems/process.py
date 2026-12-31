"""Reads the record of one decision process without judging it.

Rules, recorded steps, participation and readings are reported separately. No
step implies the next, and no combination of them yields legitimacy.
"""

from __future__ import annotations

from collections import defaultdict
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


def _rule_in_force(
    record: Mapping[str, Any], adoption_dates: Sequence[str]
) -> tuple[dict[str, Any] | None, SystemsReason | None]:
    reported = record["decided_at"]
    decided = None if reported is None else parse_time(reported, "/decided_at")
    versions = []
    for item in record["rule_versions"]:
        start = parse_time(item["in_force_from"], "/rule_versions")
        end = item["in_force_until"] and parse_time(item["in_force_until"], "/rule_versions")
        if end is not None and end <= start:
            raise OcError(
                SystemsReason.SYSTEMS_INTERVAL_INVALID, "a rule version ends before it starts"
            )
        if decided is not None and start <= decided and (end is None or decided < end):
            versions.append(item)
    if len(adoption_dates) > 1 or (reported and adoption_dates and reported not in adoption_dates):
        return None, SystemsReason.SYSTEMS_DECISION_DATE_CONFLICT
    if decided is None or not adoption_dates:
        return None, SystemsReason.SYSTEMS_DECISION_DATE_UNEVIDENCED
    if len(versions) > 1:
        return None, SystemsReason.SYSTEMS_RULE_VERSIONS_OVERLAP
    if not versions or not versions[0]["citations"]:
        return None, SystemsReason.SYSTEMS_RULE_VERSION_UNKNOWN
    return versions[0], None


def _stages(record: Mapping[str, Any], codes: set[str]) -> list[dict[str, Any]]:
    listed: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in record["stages"]:
        parse_time(item["at"], "/stages")
        listed[item["stage"]].append(item)

    rows = []
    for stage in (*SEQUENCE, *sorted(listed.keys() - set(SEQUENCE))):
        events = listed[stage]
        at = sorted({item["at"] for item in events if item["citations"]})
        claimed_at = sorted({item["at"] for item in events if not item["citations"]} - set(at))
        if claimed_at or not at:
            codes.add(SystemsReason.SYSTEMS_STAGE_NOT_EVIDENCED.value)
        if at:
            state = "EVIDENCED"
        else:
            state = "CLAIMED_WITHOUT_EVIDENCE" if claimed_at else "NOT_RECORDED"
        rows.append({"stage": stage, "state": state, "at": at, "claimed_at": claimed_at})
    times = [row["at"][0] for row in rows[: len(SEQUENCE)] if row["at"]]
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
    stages = _stages(record, codes)
    adoption_dates = next(row["at"] for row in stages if row["stage"] == "ADOPTED")
    version, code = _rule_in_force(record, adoption_dates)
    if code is not None:
        codes.add(code.value)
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
        "rule_version_at_decision": version["rule_version"] if version is not None else None,
        "rule_version_outcome": "RECORDED" if version is not None else "NO_DECISION",
        "rule_version_citations": version["citations"] if version is not None else [],
        "reported_decision_at": record["decided_at"],
        "adoption_citations": [
            {"at": item["at"], "citations": item["citations"]}
            for item in sorted(record["stages"], key=lambda item: item["at"])
            if item["stage"] == "ADOPTED" and item["citations"]
        ],
        "evidence_digest": sources.digest,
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
