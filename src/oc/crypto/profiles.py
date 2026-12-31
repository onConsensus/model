"""Versioned mechanism profiles, bounded claim checks and proof comparisons."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from graphlib import CycleError, TopologicalSorter
from types import MappingProxyType
from typing import Any

from oc.core.canonical import digest_object, load_file, loads
from oc.core.contracts import SourceRef, check_version
from oc.core.errors import OcError, Reason
from oc.core.schema import validate
from oc.crypto.access import EvidenceAccess
from oc.crypto.support import DATA, catalog
from oc.systems.catalog import Catalog
from oc.systems.evidence import Citation


class Property(StrEnum):
    COMPLETENESS = "completeness"
    SOUNDNESS = "soundness"
    KNOWLEDGE = "knowledge_soundness"
    ZERO_KNOWLEDGE = "zero_knowledge"
    POST_QUANTUM = "post_quantum"
    ANONYMITY = "anonymity"
    SECURITY = "security"


@dataclass(frozen=True, slots=True)
class Assumption:
    assumption_id: str
    statement: str
    depends_on: tuple[str, ...]
    citations: tuple[Citation, ...]


@dataclass(frozen=True, slots=True)
class PropertyNote:
    status: str
    statement: str
    assumptions: tuple[str, ...]
    citations: tuple[Citation, ...]


@dataclass(frozen=True, slots=True)
class Profile:
    profile_id: str
    revision: str
    card_id: str | None
    kind: str
    role: str | None
    setup: str
    threat_model: str
    description: str
    limits: tuple[str, ...]
    depends_on: tuple[str, ...]
    assumptions: tuple[str, ...]
    properties: Mapping[Property, PropertyNote]
    citations: tuple[Citation, ...]

    @property
    def key(self) -> str:
        return f"{self.profile_id}@{self.revision}"


def _acyclic(edges: Mapping[str, tuple[str, ...]]) -> None:
    if any(set(dependencies) - edges.keys() for dependencies in edges.values()):
        raise OcError(Reason.UNKNOWN_SOURCE, "unknown mechanism or assumption dependency")
    try:
        TopologicalSorter(edges).prepare()
    except CycleError:
        raise OcError(
            Reason.SCHEMA_INVALID, "cyclic mechanism or assumption dependencies"
        ) from None


class Profiles:
    """Curated catalogue annotations tied to one immutable evidence register."""

    def __init__(self, document: Any, cards: Catalog) -> None:
        check_version(document)
        validate(document, "v1/crypto/mechanism_profiles.schema.json")
        self.digest = digest_object("crypto.profiles", document)
        self.sources = cards.sources
        if document["evidence_digest"] != self.sources.digest:
            raise OcError(Reason.DIGEST_MISMATCH, "profile evidence register changed")
        assumptions: dict[str, Assumption] = {}
        for item in document["assumptions"]:
            name = item["assumption_id"]
            if name in assumptions:
                raise OcError(Reason.DUPLICATE_ID, "duplicate security assumption")
            assumptions[name] = Assumption(
                name, item["statement"], tuple(item["depends_on"]), self.citations(item)
            )
        _acyclic({name: row.depends_on for name, row in assumptions.items()})
        self.assumptions = MappingProxyType(assumptions)
        items: dict[str, Profile] = {}
        for item in document["profiles"]:
            properties = {
                Property(name): PropertyNote(
                    note["status"],
                    note["statement"],
                    tuple(note["assumptions"]),
                    self.citations(note),
                )
                for name, note in item["properties"].items()
            }
            row = Profile(
                item["profile_id"],
                item["revision"],
                item["card_id"],
                item["kind"],
                item["role"],
                item["setup"],
                item["threat_model"],
                item["description"],
                tuple(item["limits"]),
                tuple(item["depends_on"]),
                tuple(item["assumptions"]),
                MappingProxyType(properties),
                self.citations(item),
            )
            if row.key in items:
                raise OcError(Reason.DUPLICATE_ID, "duplicate mechanism revision")
            if row.card_id is not None and row.card_id not in cards.cards:
                raise OcError(Reason.UNKNOWN_SOURCE, "profile refers to an unknown card")
            if (row.role is not None) != (row.kind == "proof"):
                raise OcError(Reason.SCHEMA_INVALID, "only proof profiles have artifact roles")
            self.assumption_closure(row.assumptions)
            for prop, note in properties.items():
                self.assumption_closure(note.assumptions)
                if note.status == "CONDITIONAL" and (
                    prop == Property.SECURITY or not note.citations or not note.assumptions
                ):
                    raise OcError(
                        Reason.SCHEMA_INVALID, "positive properties require bounded support"
                    )
            items[row.key] = row
        _acyclic({key: row.depends_on for key, row in items.items()})
        self.items = MappingProxyType(items)

    def citations(self, item: Mapping[str, Any]) -> tuple[Citation, ...]:
        return self.sources.check(item["citations"], "/citations")

    def get(self, key: str) -> Profile:
        if key not in self.items:
            raise OcError(Reason.UNKNOWN_SOURCE, "unknown mechanism revision")
        return self.items[key]

    def assumption_closure(self, roots: tuple[str, ...]) -> tuple[str, ...]:
        remaining = list(roots)
        found: set[str] = set()
        while remaining:
            name = remaining.pop()
            if name in found:
                continue
            if name not in self.assumptions:
                raise OcError(Reason.UNKNOWN_SOURCE, "unknown security assumption")
            found.add(name)
            remaining.extend(self.assumptions[name].depends_on)
        return tuple(sorted(found))

    def provenance(self, citations: tuple[Citation, ...]) -> list[dict[str, Any]]:
        return [
            citation.to_dict() | {"source": entry.source.to_dict(), "role": entry.role}
            for citation in citations
            for entry in (self.sources.entries[citation.source_id],)
        ]

    def describe(self, row: Profile) -> dict[str, Any]:
        assumptions = self.assumption_closure(row.assumptions)
        return {
            "profile": row.key,
            "card_id": row.card_id,
            "kind": row.kind,
            "role": row.role,
            "setup": row.setup,
            "threat_model": row.threat_model,
            "description": row.description,
            "limits": list(row.limits),
            "depends_on": list(row.depends_on),
            "assumptions": [
                {
                    "id": name,
                    "statement": self.assumptions[name].statement,
                    "depends_on": list(self.assumptions[name].depends_on),
                    "sources": self.provenance(self.assumptions[name].citations),
                }
                for name in assumptions
            ],
            "properties": {
                prop.value: (
                    {
                        "status": note.status,
                        "statement": note.statement,
                        "assumptions": list(note.assumptions),
                        "sources": self.provenance(note.citations),
                    }
                    if (note := row.properties.get(prop)) is not None
                    else {"status": "NOT_DOCUMENTED"}
                )
                for prop in Property
            },
            "sources": self.provenance(row.citations),
        }

    def assess(self, request: Any, access: EvidenceAccess | None = None) -> dict[str, Any]:
        check_version(request)
        validate(request, "v1/crypto/security_claim.schema.json")
        key = request["profile"]
        prop = Property(request["property"])
        report: dict[str, Any] = {
            "schema_version": "1.0",
            "profile_digest": self.digest,
            "profile": key,
            "property": prop.value,
            "state": "UNKNOWN",
            "reason": "PROFILE_UNKNOWN",
            "missing_assumptions": [],
            "verified_sources": [],
            "security": "NOT_ESTABLISHED",
        }
        row = self.items.get(key)
        if request["profile_digest"] != self.digest or (
            row is None
            and any(item.profile_id == key.split("@")[0] for item in self.items.values())
        ):
            return report | {"state": "STALE", "reason": "PROFILE_REVISION_MISMATCH"}
        if row is None:
            return report
        if row.threat_model != request["threat_model"]:
            return report | {"reason": "THREAT_MODEL_MISMATCH"}
        note = row.properties.get(prop)
        if prop == Property.SECURITY or note is None or note.status == "OUTSIDE_SCOPE":
            return report | {"state": "UNSUPPORTED", "reason": "PROPERTY_OUTSIDE_SCOPE"}
        if note.status != "CONDITIONAL":
            return report | {"reason": "INSUFFICIENT_SOURCE_SUPPORT"}
        if set(request["assumptions"]) - self.assumptions.keys():
            return report | {"reason": "UNRECOGNIZED_ASSUMPTIONS"}
        required = self.assumption_closure(row.assumptions + note.assumptions)
        missing = sorted(set(required) - set(request["assumptions"]))
        if missing:
            return report | {"reason": "MISSING_ASSUMPTIONS", "missing_assumptions": missing}
        if access is None:
            return report | {"reason": "SOURCE_ACCESS_UNAVAILABLE"}
        citations = (
            row.citations
            + note.citations
            + tuple(c for name in required for c in self.assumptions[name].citations)
        )
        sources = self.audit(citations, access)
        unverified = next((source for source in sources if source["state"] != "VERIFIED"), None)
        if unverified is not None:
            return report | {"reason": unverified["state"]}
        return report | {
            "state": "DOCUMENTED_CONDITIONAL",
            "reason": "SCOPED_SOURCE_BYTES_VERIFIED",
            "verified_sources": sources,
            "statement": note.statement,
        }

    def audit(
        self, citations: tuple[Citation, ...], access: EvidenceAccess
    ) -> list[dict[str, Any]]:
        findings: list[dict[str, Any]] = []
        for citation in dict.fromkeys(citations):
            source = self.sources.entries[citation.source_id].source
            try:
                _, rights = access.read(source, citation.locator)
            except OcError as error:
                findings.append({"source_id": source.source_id, "state": str(error.code)})
                continue
            findings.append(
                {
                    "source_id": source.source_id,
                    "revision": source.revision,
                    "digest": source.digest,
                    "locator": citation.locator.to_dict(),
                    "state": "VERIFIED",
                    "rights_decisions": list(rights),
                }
            )
        return findings

    def profile_citations(self, row: Profile) -> tuple[Citation, ...]:
        notes = tuple(row.properties.values())
        required = self.assumption_closure(
            row.assumptions + tuple(name for note in notes for name in note.assumptions)
        )
        return (
            row.citations
            + tuple(c for note in notes for c in note.citations)
            + tuple(c for name in required for c in self.assumptions[name].citations)
        )

    def compare(
        self,
        left_key: str,
        right_key: str,
        *,
        access: EvidenceAccess | None = None,
        measurements: tuple[SourceRef, SourceRef] | None = None,
    ) -> dict[str, Any]:
        left, right = self.get(left_key), self.get(right_key)
        if left.kind != "proof" or right.kind != "proof":
            raise OcError(Reason.SCHEMA_INVALID, "proof comparison requires two proof profiles")
        report: dict[str, Any] = {
            "schema_version": "1.0",
            "profile_digest": self.digest,
            "left": self.describe(left),
            "right": self.describe(right),
            "quantitative": {"state": "UNKNOWN", "reason": "MEASUREMENTS_MISSING"},
            "security": "NOT_ESTABLISHED",
        }
        if left.role != right.role or left.threat_model != right.threat_model:
            report["quantitative"] = {"state": "INCOMPARABLE", "reason": "ROLE_OR_THREAT_MODEL"}
        elif access is not None and measurements is not None:
            report["quantitative"] = self._measure(left, right, access, measurements)
        return report

    def _measure(
        self,
        left: Profile,
        right: Profile,
        access: EvidenceAccess,
        sources: tuple[SourceRef, SourceRef],
    ) -> dict[str, Any]:
        rows = []
        for profile, source in zip((left, right), sources, strict=True):
            try:
                data, rights = access.read(source)
                measured = loads(data)
                check_version(measured)
                validate(measured, "v1/crypto/proof_measurement.schema.json")
            except OcError as error:
                return {"state": "UNKNOWN", "reason": str(error.code)}
            if (
                measured["profile"] != profile.key
                or measured["profile_digest"] != self.digest
                or measured["threat_model"] != profile.threat_model
            ):
                return {"state": "INCOMPARABLE", "reason": "MEASUREMENT_PROFILE_MISMATCH"}
            rows.append(measured | {"source": source.to_dict(), "rights_decisions": list(rights)})
        a, b = rows
        if a["scope"] != b["scope"] or a["synthetic"] != b["synthetic"]:
            return {"state": "INCOMPARABLE", "reason": "MEASUREMENT_SCOPE_MISMATCH"}
        return {"state": "REPORTED", "left": a, "right": b, "independently_reproduced": False}


@cache
def profiles() -> Profiles:
    return Profiles(load_file(DATA / "profiles.json"), catalog())
