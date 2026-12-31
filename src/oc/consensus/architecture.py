"""Compare cited architectural roles without transferring guarantees across layers."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from types import MappingProxyType
from typing import Any

from oc.core.canonical import digest_object, load_file
from oc.core.contracts import check_version
from oc.core.errors import OcError, Reason
from oc.core.schema import validate
from oc.systems.catalog import Catalog, catalog
from oc.systems.evidence import Citation, Entry, Register

DATA = Path(__file__).resolve().parent / "data"


@dataclass(frozen=True, slots=True)
class Finding:
    statement: str
    assumptions: tuple[str, ...]
    citations: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Cost:
    metric: str
    unit: str
    operation: str
    path: str
    order: str
    finding: Finding

    @property
    def scope(self) -> tuple[str, str, str, str]:
        return self.metric, self.unit, self.operation, self.path


@dataclass(frozen=True, slots=True)
class Architecture:
    profile_id: str
    revision: str
    card_id: str | None
    families: tuple[str, ...]
    topology: str
    finality: str
    claims: Mapping[str, Finding | None]
    layers: Mapping[str, Finding | None]
    paths: Mapping[str, Finding | None]
    costs: tuple[Cost, ...]
    limits: tuple[str, ...]

    @property
    def key(self) -> str:
        return f"{self.profile_id}@{self.revision}"


class Architectures:
    """Versioned annotations of public sources and the existing systems catalog."""

    def __init__(self, document: Any, cards: Catalog) -> None:
        check_version(document)
        validate(document, "v1/consensus/architecture.schema.json")
        supplemental = Register(document["source_register"])
        if cards.sources.entries.keys() & supplemental.entries.keys():
            raise OcError(
                Reason.DUPLICATE_ID, "a supplemental architecture source shadows a card source"
            )
        self.sources: Mapping[str, Entry] = MappingProxyType(
            cards.sources.entries | supplemental.entries
        )
        self.catalog = cards
        self.digest = digest_object("consensus.architectures", document)
        citations: dict[str, Citation] = {}
        for item in document["citations"]:
            citation = Citation.from_dict(item["citation"])
            name = item["citation_id"]
            if name in citations:
                raise OcError(Reason.DUPLICATE_ID, "duplicate architecture citation")
            if (
                citation.source_id not in self.sources
                or self.sources[citation.source_id].source.sensitivity != "public"
                or self.sources[citation.source_id].source.project != "onconsensus"
            ):
                raise OcError(Reason.UNKNOWN_SOURCE, "architecture needs a known public source")
            source = self.sources[citation.source_id].source
            if (source.digest, source.revision) != (item["source_digest"], item["source_revision"]):
                raise OcError(
                    Reason.EVIDENCE_STALE, "architecture cites a different source revision"
                )
            citations[name] = citation
        self.citations = MappingProxyType(citations)
        items: dict[str, Architecture] = {}
        for row in document["profiles"]:
            card_id = row["card_id"]
            if card_id is not None:
                card = cards.card(card_id)
                if (
                    card.card_version != row["card_version"]
                    or card.subject_version != row["subject_version"]
                ):
                    raise OcError(
                        Reason.EVIDENCE_STALE, "architecture cites a different catalog edition"
                    )
            elif row["card_version"] is not None or row["subject_version"] is not None:
                raise OcError(Reason.SCHEMA_INVALID, "catalogue edition without a card")
            costs = tuple(
                Cost(
                    c["metric"],
                    c["unit"],
                    c["operation"],
                    c["path"],
                    c["order"],
                    self._finding(c["finding"]),
                )
                for c in row["costs"]
            )
            if len({c.scope for c in costs}) != len(costs):
                raise OcError(Reason.DUPLICATE_ID, "ambiguous architecture cost scope")
            item = Architecture(
                row["profile_id"],
                row["revision"],
                card_id,
                tuple(row["families"]),
                row["topology"],
                row["finality"],
                self._findings(row["claims"]),
                self._findings(row["layers"]),
                self._findings(row["paths"]),
                costs,
                tuple(row["limits"]),
            )
            if item.key in items:
                raise OcError(Reason.DUPLICATE_ID, "duplicate architecture revision")
            items[item.key] = item
        self.items = MappingProxyType(items)

    def _finding(self, row: Mapping[str, Any]) -> Finding:
        names = tuple(row["citations"])
        if set(names) - self.citations.keys():
            raise OcError(Reason.UNKNOWN_SOURCE, "unknown architecture citation")
        return Finding(row["statement"], tuple(row["assumptions"]), names)

    def _findings(self, rows: Mapping[str, Any]) -> Mapping[str, Finding | None]:
        return MappingProxyType(
            {key: None if value is None else self._finding(value) for key, value in rows.items()}
        )

    def get(self, key: str) -> Architecture:
        if key not in self.items:
            if key.split("@", 1)[0] in {row.profile_id for row in self.items.values()}:
                raise OcError(Reason.EVIDENCE_STALE, "use the profile's exact architecture edition")
            raise OcError(Reason.UNKNOWN_SOURCE, "unknown consensus architecture")
        return self.items[key]

    def _attributed(self, found: Finding | None) -> dict[str, Any]:
        if found is None:
            return {"state": "UNKNOWN", "reason": "EVIDENCE_GAP"}
        return {
            "state": "DOCUMENTED",
            "statement": found.statement,
            "assumptions": list(found.assumptions),
            "sources": [
                {
                    "source": entry.source.to_dict(),
                    "locator": citation.locator.to_dict(),
                    "role": entry.role,
                }
                for name in found.citations
                for citation in (self.citations[name],)
                for entry in (self.sources[citation.source_id],)
            ],
        }

    def _cost(self, cost: Cost) -> dict[str, Any]:
        return {
            "metric": cost.metric,
            "unit": cost.unit,
            "operation": cost.operation,
            "path": cost.path,
            "order": cost.order,
            "evidence": self._attributed(cost.finding),
        }

    def describe(self, item: Architecture) -> dict[str, Any]:
        card = self.catalog.card(item.card_id) if item.card_id is not None else None
        return {
            "profile": item.key,
            "families": list(item.families),
            "topology": item.topology,
            "catalogue_card": None
            if card is None
            else {
                "card_id": card.card_id,
                "card_version": card.card_version,
                "subject_version": card.subject_version,
            },
            "finality": item.finality,
            "limits": list(item.limits),
            "claims": {key: self._attributed(found) for key, found in item.claims.items()},
            "layers": {key: self._attributed(found) for key, found in item.layers.items()},
            "paths": {key: self._attributed(found) for key, found in item.paths.items()},
            "costs": [self._cost(cost) for cost in item.costs],
        }

    def compare(self, one: str, other: str) -> dict[str, Any]:
        left, right = self.get(one), self.get(other)
        pairs = [
            {"left": self._cost(a), "right": self._cost(b)}
            for a in left.costs
            for b in right.costs
            if a.scope == b.scope and a.finding.assumptions == b.finding.assumptions
        ]
        if pairs:
            measure = "MATCHED_STRUCTURAL_SCOPE"
        elif not left.costs or not right.costs:
            measure = "EVIDENCE_GAP"
        else:
            measure = "INCOMPARABLE_SCOPE"
        return {
            "schema_version": "1.0",
            "architecture_digest": self.digest,
            "catalog_digest": self.catalog.digest,
            "left": self.describe(left),
            "right": self.describe(right),
            "cost_comparison": {"state": measure, "pairs": pairs},
            "empirical_scalability": "NOT_ESTABLISHED",
            "liveness": "NOT_ESTABLISHED",
        }


@cache
def architectures() -> Architectures:
    return Architectures(load_file(DATA / "architectures.json"), catalog())
