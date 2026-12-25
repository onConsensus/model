"""Hands cards to the claim and source interfaces.

`claim_record` writes the minimal core record, so `oc explain` and any
ClaimStore can use a card. `card_export` prepares typed claims for the claim
graph (#7). The basis is always STATED: a card repeats what a source says.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from oc.core.contracts import parse_time
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.systems.catalog import Card, Catalog, Facet, parse_facet
from oc.systems.graph import Draft, Export, Omitted, cited
from oc.systems.reasons import SystemsReason
from oc.systems.vocabulary import PROGRESS_ASSUMPTIONS, SAFETY_ASSUMPTIONS

# Which facets a guarantee rests on, for each kind of card that states one.
RESTS_ON: Mapping[tuple[str, str], tuple[str, ...]] = {
    ("protocol", "safety"): SAFETY_ASSUMPTIONS,
    ("protocol", "finality"): SAFETY_ASSUMPTIONS,
    ("protocol", "progress"): PROGRESS_ASSUMPTIONS,
    ("mechanism", "safety"): ("assumptions",),
    ("mechanism", "progress"): ("assumptions",),
    ("theorem", "establishes"): ("fault_model", "timing"),
}


def claim_record(card: Card, valid_until: str) -> dict[str, Any]:
    """The caller decides until when the reading of the sources holds."""
    parse_time(valid_until, "valid_until")
    record = {
        "schema_version": "1.0",
        "project": "onconsensus",
        "claims": [
            {
                "claim_id": f"{card.card_id}.{name}",
                "statement": facet.statement,
                "state": "active",
                "valid_until": valid_until,
                "support": [
                    {"basis": "STATED", **citation.to_dict()} for citation in facet.citations
                ],
            }
            for name, facet in card.facets.items()
            if facet.known
        ],
    }
    validate(record, "v1/core/claim.schema.json")
    return record


def source_refs(found: Catalog, card: Card) -> list[dict[str, Any]]:
    wanted = {c.source_id for facet in card.facets.values() for c in facet.citations}
    return [found.sources.entries[source_id].source.to_dict() for source_id in sorted(wanted)]


def _content(
    found: Catalog,
    subject: Mapping[str, str],
    name: str,
    facet: Facet,
    version: str,
    premises: Mapping[str, Facet],
) -> dict[str, Any]:
    unknown = [key for key, premise in premises.items() if not premise.known]
    notes = [f"Subject version: {version}.", f"Strongest source: {facet.evidence}."]
    if unknown:
        notes.append(f"Assumptions not recorded: {', '.join(unknown)}.")
    values = ", ".join(facet.values)
    return {
        # A cited sentence is not a result, so the graph must not count it as one.
        "nature": "hypothesis",
        "statement": facet.statement,
        "subject": dict(subject),
        "predicate": name,
        "object": {
            "type": "category" if values else "boolean",
            "value": values or "true",
            "unit": None,
        },
        "qualifier": " ".join(notes),
        "population_id": None,
        "setting": "editorial",
        "denominator": None,
        "assumptions": [
            {"assumption_id": key, "statement": premise.statement, "state": "stated"}
            for key, premise in premises.items()
            if premise.known
        ],
        "uncertainty": None,
        "sources": cited(found.sources, facet.citations),
    }


def card_export(found: Catalog, area: str, wanted: Iterable[str] = ()) -> Export:
    """Claims for the named cards and implementations, or for all of them."""
    drafts: list[Draft] = []
    omitted: list[Omitted] = []
    covers: set[str] = set()

    def add(
        subject_type: str,
        subject_id: str,
        facets: Mapping[str, Facet],
        version: str,
        rests_on: Mapping[str, tuple[str, ...]],
    ) -> None:
        subject = {"type": subject_type, "id": subject_id}
        covers.add(f"{subject_type}/{subject_id}")
        for name, facet in facets.items():
            claim_id = f"{area}.{subject_id}.{name}"
            if facet.gap is not None:
                omitted.append(Omitted(claim_id, SystemsReason(facet.gap)))
                continue
            premises = {key: facets[key] for key in rests_on.get(name, ())}
            drafts.append(Draft(claim_id, _content(found, subject, name, facet, version, premises)))

    for item in dict.fromkeys(wanted) or (*found.cards, *found.implementations):
        if item in found.cards:
            card = found.cards[item]
            rests_on = {name: v for (kind, name), v in RESTS_ON.items() if kind == card.kind}
            add(card.kind, item, card.facets, card.subject_version, rests_on)
        elif item in found.implementations:
            record = found.implementations[item]
            documented = {
                name: parse_facet(name, facet, found.sources, "/implementations")
                for name, facet in record["documented"].items()
            }
            # The guarantees of the mechanism are not claimed for its implementation.
            add("implementation", item, documented, record["name"], {})
        else:
            raise OcError(SystemsReason.SYSTEMS_CARD_UNKNOWN, "no card has this ID", where="card")
    return Export(tuple(drafts), tuple(omitted), frozenset(covers))
