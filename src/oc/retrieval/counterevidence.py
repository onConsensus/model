"""Read the claim log for adverse evidence, including gaps without a source."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Protocol

from oc.claims.graph import ClaimLog, claim_digest, evidence_digest
from oc.core.contracts import Locator, SourceRef
from oc.core.interfaces import ReviewRegistry
from oc.retrieval.store import document_key
from oc.review.log import Entry


@dataclass(frozen=True, slots=True)
class Pointer:
    source: SourceRef
    locator: Locator | None = None


@dataclass(frozen=True, slots=True)
class Counterpoints:
    pointers: tuple[Pointer, ...] = ()
    incomplete: bool = False


class CounterEvidence(Protocol):
    def counterevidence(self, source: SourceRef, as_of: str) -> Counterpoints: ...


class LegacyCounterEvidence(Protocol):
    def contradicting_sources(self, source_digest: str, as_of: str) -> tuple[str, ...]: ...


class RecordedCounterEvidence:
    """An as-of view over #7 events and #6 decisions.

    A digest-only graph lookup cannot distinguish an empty list from an
    unresolved dispute. The log still carries both cases and exact source
    references. These stay internal until retrieval has gated them.
    """

    def __init__(self, log: ClaimLog, reviews: ReviewRegistry | None = None) -> None:
        self._log = log
        self._reviews = reviews

    def counterevidence(self, source: SourceRef, as_of: str) -> Counterpoints:
        if source.project != self._log.project:
            return Counterpoints(incomplete=True)
        claims = {claim_digest(entry.body): entry for entry in self._log.entries("claim", as_of)}
        evidence = {
            evidence_digest(entry.body): entry for entry in self._log.entries("evidence", as_of)
        }
        by_target: dict[str, list[Entry]] = defaultdict(list)
        outgoing: dict[str, list[Entry]] = defaultdict(list)
        for edge in self._log.entries("edge", as_of):
            by_target[edge.body["target"]].append(edge)
            if edge.body["relation"] == "contradicts":
                outgoing[edge.body["source"]].append(edge)
        statuses: dict[str, list[Entry]] = defaultdict(list)
        for status in self._log.entries("status", as_of):
            statuses[status.body["target"]].append(status)

        key = document_key(source)
        linked: set[str] = set()
        for digest, entry in claims.items():
            cited = _pointers(entry)
            supports = [
                _pointers(evidence[edge.body["source"]])[0]
                for edge in by_target[digest]
                if edge.body["relation"] == "supports"
            ]
            if any(document_key(pointer.source) == key for pointer in (*cited, *supports)):
                linked.add(entry.body["claim_id"])

        nodes = claims | evidence
        result: dict[Pointer, None] = {}
        incomplete = False
        for digest, claim in claims.items():
            if claim.body["claim_id"] not in linked:
                continue
            adverse = self._against(digest, by_target, evidence)
            for edge in adverse:
                pointers = _pointers(nodes[edge.body["source"]])
                distinct = [
                    pointer
                    for pointer in pointers
                    if document_key(pointer.source) != key or pointer.locator is not None
                ]
                result.update(dict.fromkeys(distinct))
                if not distinct and not self._resolved(digest, edge.index, statuses, as_of):
                    incomplete = True
            for event in statuses[digest]:
                if event.body["state"] == "retracted" or (
                    event.body["state"] == "disputed"
                    and not adverse
                    and not self._resolved(digest, event.index, statuses, as_of)
                ):
                    incomplete = True
        # A recorded contradiction has two sides. A search that finds the
        # objecting record first must still surface the claim it contradicts.
        for digest, node in nodes.items():
            if not outgoing[digest] or not any(
                document_key(pointer.source) == key for pointer in _pointers(node)
            ):
                continue
            for edge in outgoing[digest]:
                target = edge.body["target"]
                pointers = (
                    *_pointers(nodes[target]),
                    *(
                        _pointers(evidence[link.body["source"]])[0]
                        for link in by_target[target]
                        if link.body["relation"] == "supports"
                    ),
                )
                distinct = [
                    pointer
                    for pointer in pointers
                    if document_key(pointer.source) != key or pointer.locator is not None
                ]
                result.update(dict.fromkeys(distinct))
                if not distinct:
                    incomplete = True
        return Counterpoints(tuple(result), incomplete)

    def references(self, source: SourceRef, as_of: str) -> tuple[Pointer, ...]:
        """One claim hop through co-citations or an explicit premise edge."""
        if source.project != self._log.project:
            return ()
        claims = {claim_digest(entry.body): entry for entry in self._log.entries("claim", as_of)}
        pinned = {digest: _pointers(entry) for digest, entry in claims.items()}
        key = document_key(source)
        from_claims = {
            digest
            for digest, pointers in pinned.items()
            if any(document_key(pointer.source) == key for pointer in pointers)
        }
        evidence = {
            evidence_digest(entry.body): entry for entry in self._log.entries("evidence", as_of)
        }
        edges = tuple(self._log.entries("edge", as_of))
        for edge in edges:
            if edge.body["relation"] != "supports":
                continue
            pointer = _pointers(evidence[edge.body["source"]])[0]
            if document_key(pointer.source) == key:
                from_claims.add(edge.body["target"])
        candidates = from_claims | {
            edge.body["target"]
            for edge in edges
            if edge.body["relation"] == "derived_from" and edge.body["source"] in from_claims
        }
        return tuple(
            dict.fromkeys(
                pointer
                for digest in sorted(candidates)
                for pointer in pinned[digest]
                if document_key(pointer.source) != key
            )
        )

    @staticmethod
    def _against(
        digest: str,
        by_target: dict[str, list[Entry]],
        evidence: dict[str, Entry],
    ) -> list[Entry]:
        adverse = []
        for edge in by_target[digest]:
            relation, other = edge.body["relation"], edge.body["source"]
            if relation in {"contradicts", "disputes"}:
                adverse.append(edge)
            elif relation == "supports":
                adverse.extend(
                    attempt
                    for attempt in by_target[other]
                    if attempt.body["relation"] == "reproduces"
                    and evidence[attempt.body["source"]].body["finding"] == "negative"
                )
        return adverse

    def _resolved(
        self, digest: str, objection_index: int, statuses: dict[str, list[Entry]], as_of: str
    ) -> bool:
        if self._reviews is None:
            return False
        return any(
            status.index > objection_index
            and status.body["state"] == "resolved"
            and status.body["receipt"] is not None
            and any(
                decision.subject_digest == digest
                and decision.decision_type == "dispute_resolution"
                and decision.role == "editor"
                and decision.receipt_digest == status.body["receipt"]
                and decision.decided_at <= status.at
                for decision in self._reviews.decisions(digest, as_of)
            )
            for status in statuses[digest]
        )


def _pointers(entry: Entry) -> tuple[Pointer, ...]:
    if entry.kind == "evidence":
        locator = entry.body.get("locator")
        return (
            Pointer(
                SourceRef.from_dict(dict(entry.body["source"])),
                Locator.from_dict(locator) if locator is not None else None,
            ),
        )
    return tuple(
        Pointer(SourceRef.from_dict(dict(item["source"])), Locator.from_dict(item["locator"]))
        for item in entry.body["sources"]
    )
