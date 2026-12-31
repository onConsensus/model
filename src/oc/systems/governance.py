"""Cited governance concepts and cross-domain comparisons."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from types import MappingProxyType
from typing import Any

from oc.core.canonical import digest_object, load_file
from oc.core.contracts import check_version
from oc.core.errors import OcError, Reason
from oc.core.schema import validate
from oc.systems.catalog import Catalog, catalog
from oc.systems.evidence import DATA, Citation, Register

CONTRACT = "v1/systems/governance_ontology.schema.json"


DIMENSIONS: Mapping[str, tuple[str, ...]] = {
    "authority": (),
    "fairness": (),
    "representation": (),
    "participation": ("membership", "quorum"),
    "decision_efficiency": ("progress_timing", "progress"),
}


@dataclass(frozen=True, slots=True)
class Finding:
    statement: str
    basis: str
    conditions: tuple[str, ...]
    citations: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Profile:
    key: str
    name: str
    domain: str
    family: str
    definition: Finding
    facets: Mapping[str, Finding | None]
    relationships: tuple[tuple[str, str], ...]
    observations: tuple[str, ...]
    limits: tuple[str, ...]


class Governance:
    """An adjunct to the existing mechanism catalog and source register."""

    def __init__(self, document: Any, cards: Catalog) -> None:
        check_version(document)
        validate(document, CONTRACT)
        added = Register(document["sources"])
        if added.entries.keys() & cards.sources.entries.keys():
            raise OcError(Reason.DUPLICATE_ID, "a governance source shadows a mechanism source")
        self.sources = MappingProxyType(cards.sources.entries | added.entries)
        self.catalog = cards
        self.digest = digest_object("systems.governance_ontology", document)
        references: dict[str, Citation] = {}
        for record in document["citations"]:
            name = record["citation_id"]
            citation = Citation.from_dict(record)
            if name in references:
                raise OcError(Reason.DUPLICATE_ID, "duplicate governance citation")
            entry = self.sources.get(citation.source_id)
            if (
                entry is None
                or entry.source.project != "onconsensus"
                or entry.source.sensitivity != "public"
            ):
                raise OcError(
                    Reason.UNKNOWN_SOURCE, "expected a registered public governance source"
                )
            if (entry.source.revision, entry.source.digest) != (
                record["source_revision"],
                record["source_digest"],
            ):
                raise OcError(Reason.EVIDENCE_STALE, "wrong revision for governance citation")
            references[name] = citation
        self.references = MappingProxyType(references)
        self.observations = {row["observation_id"]: row for row in cards.document["observations"]}
        profiles = {}
        for row in document["profiles"]:
            key = f"{row['profile_id']}@{row['revision']}"
            if key in profiles:
                raise OcError(Reason.DUPLICATE_ID, "duplicate governance profile")
            if row["definition"] is None:
                raise OcError(Reason.SCHEMA_INVALID, "profile needs a sourced definition")
            observed: list[str] = []
            for pin in row["observations"]:
                name = pin["observation_id"]
                if name in observed or name not in self.observations:
                    raise OcError(
                        Reason.UNKNOWN_SOURCE, "unknown or repeated governance observation"
                    )
                item = self.observations[name]
                binding = item | {
                    "sources": cards.sources.references(
                        Citation.from_dict(citation) for citation in item["citations"]
                    )
                }
                if digest_object("systems.governance_observation", binding) != pin["digest"]:
                    raise OcError(Reason.EVIDENCE_STALE, "governance observation changed")
                observed.append(name)
            profiles[key] = Profile(
                key,
                row["name"],
                row["domain"],
                row["family"],
                self._finding(row["definition"]),
                MappingProxyType(
                    {k: None if v is None else self._finding(v) for k, v in row["facets"].items()}
                ),
                tuple((rel["relation"], rel["target"]) for rel in row["relationships"]),
                tuple(observed),
                tuple(row["limits"]),
            )
        for profile in profiles.values():
            if any(
                target == profile.key or target not in profiles
                for _, target in profile.relationships
            ):
                raise OcError(Reason.UNKNOWN_SOURCE, "invalid governance relationship target")
        self.profiles: Mapping[str, Profile] = MappingProxyType(profiles)

    def _finding(self, row: Mapping[str, Any]) -> Finding:
        ids = tuple(row["citations"])
        if set(ids) - self.references.keys():
            raise OcError(Reason.UNKNOWN_SOURCE, "unknown governance citation")
        if row["basis"] == "OBSERVATION" and any(
            self.sources[self.references[name].source_id].role != "EVIDENCE" for name in ids
        ):
            raise OcError(Reason.SCHEMA_INVALID, "an observation needs a recorded evidence source")
        return Finding(row["statement"], row["basis"], tuple(row["conditions"]), ids)

    def _fact(self, finding: Finding | None) -> dict[str, Any]:
        if finding is None:
            return {"status": "UNKNOWN", "reason": "EVIDENCE_GAP"}
        return {
            "status": "DOCUMENTED",
            "statement": finding.statement,
            "basis": finding.basis,
            "conditions": list(finding.conditions),
            "sources": [
                {
                    "source": entry.source.to_dict(),
                    "role": entry.role,
                    "locator": citation.locator.to_dict(),
                }
                for name in finding.citations
                for citation in (self.references[name],)
                for entry in (self.sources[citation.source_id],)
            ],
        }

    def describe(self, profile: Profile) -> dict[str, Any]:
        observations = []
        for name in profile.observations:
            found = self.observations[name]
            observations.append(
                found
                | {
                    "basis": "OBSERVATION",
                    "sources": self.catalog.sources.references(
                        Citation.from_dict(item) for item in found["citations"]
                    ),
                }
            )
        return {
            "profile": profile.key,
            "name": profile.name,
            "domain": profile.domain,
            "family": profile.family,
            "definition": self._fact(profile.definition),
            "facets": {k: self._fact(v) for k, v in profile.facets.items()},
            "relationships": [
                {"relation": rel, "target": name} for rel, name in profile.relationships
            ],
            "recorded_observations": observations,
            "limits": list(profile.limits),
        }

    def view(self, key: str) -> dict[str, Any]:
        if key in self.profiles:
            return self.describe(self.profiles[key])
        if key.split("@", 1)[0] in {item.split("@", 1)[0] for item in self.profiles}:
            raise OcError(Reason.EVIDENCE_STALE, "use the profile's exact governance edition")
        card = self.catalog.card(key)
        if card.kind != "protocol" or not card.node_id.startswith("agreement."):
            raise OcError(
                Reason.UNKNOWN_SOURCE, "expected a governance profile or consensus protocol"
            )
        return {
            "domain": "TECHNICAL",
            "profile": card.card_id,
            "card_version": card.card_version,
            "subject_version": card.subject_version,
            "name": card.name,
            "facets": {
                name: card.facets[name].to_dict()
                for name in (
                    "problem",
                    "membership",
                    "quorum",
                    "safety",
                    "progress_timing",
                    "progress",
                )
            },
            "sources": self.catalog.sources.references(card.citations()),
        }

    @staticmethod
    def _dimension(view: Mapping[str, Any], name: str) -> dict[str, Any]:
        facets = view["facets"]
        if view["domain"] == "TECHNICAL":
            related = DIMENSIONS[name]
            return {
                "institutional_status": "OUTSIDE_TECHNICAL_SCOPE",
                "technical_context": [key for key in related if facets[key]["gap"] is None],
            }
        return {"institutional_status": facets[name]["status"], "technical_context": []}

    def compare(self, one: str, other: str) -> dict[str, Any]:
        left, right = self.view(one), self.view(other)
        return {
            "schema_version": "1.0",
            "catalog_digest": self.catalog.digest,
            "governance_digest": self.digest,
            "left": left,
            "right": right,
            "comparison_scope": (
                "CROSS_DOMAIN_DESCRIPTIVE" if left["domain"] != right["domain"] else "DESCRIPTIVE"
            ),
            "dimensions": [
                {
                    "dimension": name,
                    "left": self._dimension(left, name),
                    "right": self._dimension(right, name),
                }
                for name in DIMENSIONS
            ],
            "transfer_of_guarantees": "NOT_ESTABLISHED",
            "institutional_outcome": "UNASSESSED",
        }


@cache
def governance() -> Governance:
    return Governance(load_file(DATA / "governance.json"), catalog())
