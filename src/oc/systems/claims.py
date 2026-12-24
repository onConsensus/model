"""Hands cards to the claim and source interfaces.

Each known facet becomes a claim in the minimal core record, supported by the
same SourceRefs, so `oc explain` and any ClaimStore can use it. The basis is
always STATED: a card repeats what a source says.
"""

from __future__ import annotations

from typing import Any

from oc.core.contracts import parse_time
from oc.core.schema import validate
from oc.systems.catalog import Card, Catalog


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
