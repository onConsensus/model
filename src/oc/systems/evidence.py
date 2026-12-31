"""The evidence register: exact sources, and works that were only referenced.

A source is a core SourceRef, so whoever owns versioned sources can resolve it
unchanged. The register grants no right to read anything.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from oc.core.canonical import digest_bytes, digest_object, load_file
from oc.core.contracts import Locator, SourceRef, check_version
from oc.core.errors import OcError, Reason
from oc.core.paths import line_span, read_below
from oc.core.schema import validate
from oc.systems.reasons import SystemsReason

DATA = Path(__file__).resolve().parent / "data"
CONTRACT = "v1/systems/evidence.schema.json"


@dataclass(frozen=True, slots=True)
class Citation:
    source_id: str
    locator: Locator

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Citation:
        return cls(data["source_id"], Locator.from_dict(data["locator"]))

    def to_dict(self) -> dict[str, Any]:
        return {"source_id": self.source_id, "locator": self.locator.to_dict()}


@dataclass(frozen=True, slots=True)
class Entry:
    source: SourceRef
    title: str
    edition: str
    role: str


class Register:
    def __init__(self, document: Any) -> None:
        check_version(document)
        validate(document, CONTRACT)
        self.digest = digest_object("systems.evidence", document)
        self.entries: dict[str, Entry] = {}
        for item in document["sources"]:
            source = SourceRef.from_dict(item["source"])
            if source.source_id in self.entries:
                raise OcError(Reason.DUPLICATE_ID, "two sources share an ID", where="/sources")
            self.entries[source.source_id] = Entry(
                source, item["title"], item["edition"], item["role"]
            )
        self.works: dict[str, dict[str, Any]] = {w["work_id"]: w for w in document["works"]}
        if len(self.works) != len(document["works"]):
            raise OcError(Reason.DUPLICATE_ID, "two works share an ID", where="/works")

    def check(self, citations: Iterable[Mapping[str, Any]], where: str) -> tuple[Citation, ...]:
        """Parse citations. Each must name a source in this register."""
        found = tuple(Citation.from_dict(item) for item in citations)
        for citation in found:
            if citation.source_id not in self.entries:
                raise OcError(
                    SystemsReason.SYSTEMS_SOURCE_UNKNOWN,
                    "a citation names a source outside the register",
                    where=where,
                )
        return found

    def level(self, citations: Iterable[Citation]) -> str:
        """The strongest role among the cited sources, or NONE."""
        roles = {self.entries[citation.source_id].role for citation in citations}
        for role in ("PRIMARY", "IMPLEMENTATION", "EVIDENCE", "SECONDARY"):
            if role in roles:
                return role
        return "NONE"

    def references(self, citations: Iterable[Citation]) -> list[dict[str, Any]]:
        """Resolve registered sources with their pinned revisions and evidence roles."""
        return [
            {
                "source": entry.source.to_dict(),
                "role": entry.role,
                "title": entry.title,
                "edition": entry.edition,
            }
            for entry in (
                self.entries[source_id] for source_id in sorted({c.source_id for c in citations})
            )
        ]


@cache
def register() -> Register:
    return Register(load_file(DATA / "evidence.json"))


def verify(found: Register, citations: Iterable[Citation], root: Path) -> list[dict[str, Any]]:
    """Check cited lines against local checkouts at `root/<owner>/<repository>`.

    The caller supplies checkouts it may read. Nothing is fetched, and a source
    without a checkout is ABSENT, never verified.
    """
    by_source: dict[str, set[Locator]] = {}
    for citation in citations:
        by_source.setdefault(citation.source_id, set()).add(citation.locator)
    report = []
    for source_id in sorted(by_source):
        source = found.entries[source_id].source
        row: dict[str, Any] = {"source_id": source_id, "locators": len(by_source[source_id])}
        checkout = root / source.repository
        if not checkout.is_dir():
            checkout = root / source.repository.lower()
        try:
            data = read_below(checkout, source.path)
        except OcError:
            report.append(row | {"state": "ABSENT", "code": SystemsReason.SYSTEMS_SOURCE_ABSENT})
            continue
        stale = digest_bytes(data) != source.digest
        for locator in by_source[source_id]:
            try:
                span = line_span(data, locator.start_line, locator.end_line)
            except OcError:
                stale = True
                continue
            stale = stale or digest_bytes(span) != locator.span_digest
        if stale:
            row |= {"state": "CHANGED", "code": SystemsReason.SYSTEMS_LOCATOR_STALE}
        else:
            row |= {"state": "VERIFIED", "code": None}
        report.append(row)
    return report
