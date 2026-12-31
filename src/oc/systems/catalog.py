"""Mechanism cards, and what two cards' assumptions have in common."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from oc.core.canonical import digest_object, load_file
from oc.core.contracts import check_version
from oc.core.errors import OcError, Reason
from oc.core.schema import validate
from oc.systems.evidence import DATA, Citation, Register, register
from oc.systems.reasons import SystemsReason
from oc.systems.vocabulary import FACETS, PROGRESS_ASSUMPTIONS, TOKENS

CONTRACT = "v1/systems/catalog.schema.json"


@dataclass(frozen=True, slots=True)
class Facet:
    values: tuple[str, ...]
    statement: str | None
    citations: tuple[Citation, ...]
    gap: str | None
    gap_detail: str | None
    evidence: str

    @property
    def known(self) -> bool:
        return self.gap is None

    @property
    def comparable(self) -> bool:
        return self.known and bool(self.values)

    def to_dict(self) -> dict[str, Any]:
        gap = None if self.gap is None else {"code": self.gap, "detail": self.gap_detail}
        return {
            "values": list(self.values),
            "statement": self.statement,
            "citations": [citation.to_dict() for citation in self.citations],
            "gap": gap,
            "evidence": self.evidence,
        }


@dataclass(frozen=True, slots=True)
class Card:
    card_id: str
    card_version: int
    kind: str
    node_id: str
    name: str
    subject_version: str
    works: tuple[str, ...]
    facets: Mapping[str, Facet]
    work_locators: tuple[tuple[str, str | None], ...] = ()

    @property
    def gaps(self) -> list[dict[str, str]]:
        return [
            {"facet": name, "code": facet.gap, "detail": facet.gap_detail or ""}
            for name, facet in self.facets.items()
            if facet.gap is not None
        ]

    def citations(self) -> Iterator[Citation]:
        for facet in self.facets.values():
            yield from facet.citations

    def to_dict(self) -> dict[str, Any]:
        return {
            "card_id": self.card_id,
            "card_version": self.card_version,
            "kind": self.kind,
            "node_id": self.node_id,
            "name": self.name,
            "subject_version": self.subject_version,
            "works": list(self.works),
            "facets": {name: facet.to_dict() for name, facet in self.facets.items()},
            "gaps": self.gaps,
        }


def parse_facet(name: str, data: Mapping[str, Any], sources: Register, where: str) -> Facet:
    """A facet is a cited statement or a named gap. Anything between is refused."""
    stated = data["statement"] is not None
    citations = sources.check(data["citations"], where)
    gap = data["gap"]
    if stated == (gap is not None) or stated != bool(citations) or (data["values"] and not stated):
        raise OcError(
            SystemsReason.SYSTEMS_FACET_UNSUPPORTED,
            "a facet needs a cited statement or a named gap, and not both",
            where=where,
        )
    allowed = TOKENS.get(name)
    if allowed is not None and not allowed.issuperset(data["values"]):
        raise OcError(
            SystemsReason.SYSTEMS_FACET_UNSUPPORTED,
            "a value is outside the controlled vocabulary",
            where=where,
        )
    return Facet(
        values=tuple(sorted(data["values"])),
        statement=data["statement"],
        citations=citations,
        gap=None if gap is None else gap["code"],
        gap_detail=None if gap is None else gap["detail"],
        evidence=sources.level(citations),
    )


class Catalog:
    def __init__(self, document: Any, sources: Register) -> None:
        check_version(document)
        validate(document, CONTRACT)
        self.document = document
        self.sources = sources
        self.digest = digest_object("systems.catalog", document)
        self.cards: dict[str, Card] = {}
        nodes = {node["node_id"]: node["parent"] for node in document["taxonomy"]}
        self._check_taxonomy(nodes)
        for data in document["cards"]:
            card = self._card(data, nodes)
            if card.card_id in self.cards:
                raise OcError(Reason.DUPLICATE_ID, "two cards share an ID", where="/cards")
            self.cards[card.card_id] = card
        for item in document["distinctions"]:
            self._known(item["left"], item["right"])
            sources.check(item["citations"], "/distinctions")
        for item in document["observations"]:
            self._known(*item["relates_to"])
            sources.check(item["citations"], "/observations")
        self.implementations: dict[str, dict[str, Any]] = {}
        for item in document["implementations"]:
            self._known(item["mechanism"])
            sources.check(item["citations"], "/implementations")
            if item["implementation_id"] in self.implementations:
                raise OcError(
                    Reason.DUPLICATE_ID, "two implementations share an ID", where="/implementations"
                )
            if not set(item["documented"]) <= set(FACETS[self.cards[item["mechanism"]].kind]):
                raise OcError(
                    SystemsReason.SYSTEMS_FACET_MISSING,
                    "the mechanism has no such facet",
                    where="/implementations",
                )
            for name, facet in item["documented"].items():
                parse_facet(name, facet, sources, f"/implementations/{item['implementation_id']}")
            self.implementations[item["implementation_id"]] = item

    def _check_taxonomy(self, nodes: Mapping[str, str | None]) -> None:
        if len(nodes) != len(self.document["taxonomy"]):
            raise OcError(Reason.DUPLICATE_ID, "two nodes share an ID", where="/taxonomy")
        for start in nodes:
            seen = set()
            node: str | None = start
            while node is not None:
                if node in seen or node not in nodes:
                    raise OcError(
                        SystemsReason.SYSTEMS_REFERENCE_UNKNOWN,
                        "a taxonomy node has no path to a root",
                        where="/taxonomy",
                    )
                seen.add(node)
                node = nodes[node]

    def _known(self, *card_ids: str) -> None:
        if not all(card_id in self.cards for card_id in card_ids):
            raise OcError(
                SystemsReason.SYSTEMS_REFERENCE_UNKNOWN, "a record refers to a card that is absent"
            )

    def _card(self, data: Mapping[str, Any], nodes: Mapping[str, Any]) -> Card:
        where = f"/cards/{data['card_id']}"
        if data["node_id"] not in nodes:
            raise OcError(SystemsReason.SYSTEMS_REFERENCE_UNKNOWN, "unknown node", where=where)
        work_locators = tuple((work["work_id"], work["section"]) for work in data["works"])
        if not all(work_id in self.sources.works for work_id, _ in work_locators):
            raise OcError(SystemsReason.SYSTEMS_REFERENCE_UNKNOWN, "unknown work", where=where)
        required = FACETS[data["kind"]]
        if set(data["facets"]) != set(required):
            raise OcError(
                SystemsReason.SYSTEMS_FACET_MISSING,
                "the facets are not the ones this kind of card must state",
                where=where,
            )
        return Card(
            card_id=data["card_id"],
            card_version=data["card_version"],
            kind=data["kind"],
            node_id=data["node_id"],
            name=data["name"],
            subject_version=data["subject_version"],
            works=tuple(work_id for work_id, _ in work_locators),
            work_locators=work_locators,
            facets={
                name: parse_facet(name, data["facets"][name], self.sources, f"{where}/{name}")
                for name in required
            },
        )

    def card(self, card_id: str) -> Card:
        try:
            return self.cards[card_id]
        except KeyError:
            raise OcError(
                SystemsReason.SYSTEMS_CARD_UNKNOWN, "no card has this ID", where="card"
            ) from None

    def citations(self) -> Iterator[Citation]:
        """Every citation in the document, wherever it appears."""
        yield from _find_citations(self.document)


def _find_citations(value: Any) -> Iterator[Citation]:
    if isinstance(value, dict):
        if value.keys() == {"source_id", "locator"}:
            yield Citation.from_dict(value)
        else:
            for item in value.values():
                yield from _find_citations(item)
    elif isinstance(value, list):
        for item in value:
            yield from _find_citations(item)


def load_catalog(directory: Path) -> Catalog:
    """Load `evidence.json` and `catalog.json` from one directory."""
    return Catalog(
        load_file(directory / "catalog.json"), Register(load_file(directory / "evidence.json"))
    )


@cache
def catalog() -> Catalog:
    return Catalog(load_file(DATA / "catalog.json"), register())


def compare(found: Catalog, left_id: str, right_id: str) -> dict[str, Any]:
    """An assumption delta. An unknown is never counted as agreement."""
    left, right = found.card(left_id), found.card(right_id)
    if left.kind != right.kind:
        raise OcError(
            SystemsReason.SYSTEMS_KIND_MISMATCH, "cards of different kinds state different things"
        )
    rows = []
    for name in FACETS[left.kind]:
        one, two = left.facets[name], right.facets[name]
        relation = _relation(one, two)
        codes = {facet.gap for facet in (one, two) if facet.gap is not None}
        if "SECONDARY" in (one.evidence, two.evidence):
            codes.add(SystemsReason.SYSTEMS_SECONDARY_ONLY.value)
        rows.append(
            {
                "facet": name,
                "relation": relation,
                "only_left": sorted(set(one.values) - set(two.values)),
                "only_right": sorted(set(two.values) - set(one.values)),
                "left": one.to_dict(),
                "right": two.to_dict(),
                "reason_codes": sorted(codes),
            }
        )
    by_relation = {
        relation: [row["facet"] for row in rows if row["relation"] == relation]
        for relation in ("SAME", "DIFFERENT", "NOT_COMPARABLE", "UNKNOWN")
    }
    distinctions = [
        item
        for item in found.document["distinctions"]
        if {item["left"], item["right"]} == {left_id, right_id}
    ]
    return {
        "left": left_id,
        "right": right_id,
        "kind": left.kind,
        "catalog_digest": found.digest,
        "evidence_digest": found.sources.digest,
        "card_revisions": {
            side: {"card_version": card.card_version, "subject_version": card.subject_version}
            for side, card in (("left", left), ("right", right))
        },
        "sources": found.sources.references(
            (*left.citations(), *right.citations(), *_find_citations(distinctions))
        ),
        "summary": by_relation,
        "facets": rows,
        "distinctions": distinctions,
        "notes": [
            "SAME means that the recorded values match. It does not say that one guarantee "
            "implies the other.",
            "This compares published descriptions. It says nothing about what onConsensus runs.",
        ],
    }


def _relation(one: Facet, two: Facet) -> str:
    if not one.known or not two.known:
        return "UNKNOWN"
    if not one.values or not two.values:
        return "NOT_COMPARABLE"
    return "SAME" if one.values == two.values else "DIFFERENT"


def progress_conclusion(card: Card, assumed: Mapping[str, Sequence[str]]) -> dict[str, Any]:
    """May a progress guarantee be carried over to a setting?

    `assumed` maps a facet to the values the reader states for their setting.
    The conclusion is conditional at best: it repeats what the source says and
    never predicts what a running system will do.
    """
    if card.kind != "protocol":
        raise OcError(
            SystemsReason.SYSTEMS_KIND_MISMATCH, "only a protocol card states a progress guarantee"
        )
    if not set(assumed) <= set(PROGRESS_ASSUMPTIONS):
        raise OcError(
            SystemsReason.SYSTEMS_REFERENCE_UNKNOWN, "not an assumption that progress rests on"
        )
    codes: set[str] = set()
    checks = []
    for name in PROGRESS_ASSUMPTIONS:
        facet = card.facets[name]
        stated = tuple(sorted(set(assumed.get(name, ()))))
        if not TOKENS[name].issuperset(stated):
            raise OcError(
                SystemsReason.SYSTEMS_REFERENCE_UNKNOWN, "a value is outside the vocabulary"
            )
        timing = name == "progress_timing"
        if not facet.comparable or not stated:
            state = "UNKNOWN"
            code = (
                SystemsReason.SYSTEMS_TIMING_UNKNOWN
                if timing
                else SystemsReason.SYSTEMS_ASSUMPTION_UNKNOWN
            )
            codes.add(code.value)
        elif stated != facet.values:
            state = "DIFFERENT"
            code = (
                SystemsReason.SYSTEMS_TIMING_NOT_MET
                if timing
                else SystemsReason.SYSTEMS_ASSUMPTION_DIFFERS
            )
            codes.add(code.value)
        else:
            state = "SAME"
        checks.append(
            {
                "assumption": name,
                "required": list(facet.values),
                "stated": list(stated),
                "state": state,
            }
        )
    progress = card.facets["progress"]
    if progress.gap is not None:
        codes.add(progress.gap)
    return {
        "card_id": card.card_id,
        "outcome": "UNKNOWN" if codes else "CONDITIONAL",
        "reason_codes": sorted(codes),
        "guarantee": None if codes else progress.to_dict(),
        "assumptions": checks,
        "failure_boundary": card.facets["failure_boundary"].to_dict(),
    }


def implementation_view(found: Catalog, implementation_id: str) -> dict[str, Any]:
    """Documentation of one implementation next to the mechanism it names.

    Guarantees of the mechanism are not copied across: conformance has not
    been assessed for anything in this catalog.
    """
    item = found.implementations.get(implementation_id)
    if item is None:
        raise OcError(
            SystemsReason.SYSTEMS_NOT_AN_IMPLEMENTATION,
            "no implementation record has this ID; a publication about a mechanism is not one",
        )
    card = found.card(item["mechanism"])
    rows = []
    for name, data in sorted(item["documented"].items()):
        documented = parse_facet(name, data, found.sources, name)
        rows.append(
            {
                "facet": name,
                "relation": _relation(card.facets[name], documented),
                "mechanism": card.facets[name].to_dict(),
                "implementation": documented.to_dict(),
            }
        )
    return {
        "implementation_id": implementation_id,
        "name": item["name"],
        "mechanism": card.card_id,
        "conformance": item["conformance"],
        "reason_codes": [SystemsReason.SYSTEMS_CONFORMANCE_NOT_ASSESSED.value],
        "documented": rows,
        "not_documented": [name for name in FACETS[card.kind] if name not in item["documented"]],
    }
