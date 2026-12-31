"""Catalog metadata and exact, optional scientific search constraints."""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

from oc.bibliography.identifiers import parse
from oc.core.contracts import Locator, SourceRef, parse_time
from oc.core.errors import OcError


def normalized(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def identifier(value: str) -> str | None:
    try:
        return str(parse(value))
    except (OcError, ValueError):
        return None


@dataclass(frozen=True, slots=True)
class Reference:
    relation: str
    target: SourceRef
    recorded_at: str
    locator: Locator | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Reference:
        parse_time(data["recorded_at"], "reference recorded_at")
        return cls(
            data["relation"],
            SourceRef.from_dict(data["target"]),
            data["recorded_at"],
            None if data.get("locator") is None else Locator.from_dict(data["locator"]),
        )


@dataclass(frozen=True, slots=True)
class Metadata:
    """Optional catalog statements about exactly one source revision."""

    title: str | None = None
    identifiers: tuple[str, ...] = ()
    domains: tuple[str, ...] = ()
    methodologies: tuple[str, ...] = ()
    assumptions: tuple[str, ...] = ()
    evidence_status: str | None = None
    publication_stage: str | None = None
    facets: tuple[str, ...] = ()
    references: tuple[Reference, ...] = ()

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Metadata:
        return cls(
            title=data.get("title"),
            identifiers=tuple(data.get("identifiers", ())),
            domains=tuple(data.get("domains", ())),
            methodologies=tuple(data.get("methodologies", ())),
            assumptions=tuple(data.get("assumptions", ())),
            evidence_status=data.get("evidence_status"),
            publication_stage=data.get("publication_stage"),
            facets=tuple(data.get("facets", ())),
            references=tuple(Reference.from_dict(link) for link in data.get("references", ())),
        )

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        for key in ("publication_stage", "facets", "references"):
            if not data[key]:
                del data[key]
        return data


@dataclass(frozen=True, slots=True)
class Filters:
    revision: str | None = None
    domain: str | None = None
    methodology: str | None = None
    assumptions: tuple[str, ...] = ()
    evidence_status: str | None = None

    def matches(self, metadata: Metadata) -> bool:
        return (
            (self.domain is None or normalized(self.domain) in _labels(metadata.domains))
            and (
                self.methodology is None
                or normalized(self.methodology) in _labels(metadata.methodologies)
            )
            and _labels(self.assumptions) <= _labels(metadata.assumptions)
            and (
                self.evidence_status is None
                or (
                    metadata.evidence_status is not None
                    and normalized(self.evidence_status) == normalized(metadata.evidence_status)
                )
            )
        )


def _labels(values: tuple[str, ...]) -> set[str]:
    return {normalized(value) for value in values}
