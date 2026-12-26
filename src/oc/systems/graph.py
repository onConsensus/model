"""Extends a claim graph (#7) with claims that other records state.

Nothing here is evidence. A draft carries a statement, its sources and its
assumptions; support, review and settlement are left to people and to #7.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from oc.claims.graph import FORMAT, ClaimLog, Node, claim_digest, new_graph
from oc.claims.reasons import ClaimsReason
from oc.core.canonical import load_file
from oc.core.cli import OK, emit
from oc.core.contracts import parse_time
from oc.core.errors import OcError, Reason
from oc.core.schema import validate
from oc.review.log import entry_digest, read_log
from oc.systems.evidence import Citation, Register
from oc.systems.reasons import SystemsReason

REPORT = "v1/systems/graph_report.schema.json"
# What a person may change without the export undoing it, or what only the graph knows.
_NOT_COMPARED = frozenset({"revision", "previous_revision", "valid_from", "nature"})


@dataclass(frozen=True, slots=True)
class Draft:
    """A claim without its place in a graph."""

    claim_id: str
    content: Mapping[str, Any]
    rests_on: tuple[str, ...] = ()
    disputed: StrEnum | None = None


@dataclass(frozen=True, slots=True)
class Omitted:
    """Something the record holds that the graph will not show."""

    item: str
    reason: StrEnum


@dataclass(frozen=True, slots=True)
class Export:
    """Everything one record states. `covers` tells which earlier claims it stands for."""

    drafts: tuple[Draft, ...]
    omitted: tuple[Omitted, ...]
    covers: frozenset[str]  # subject IDs, as `type/id`


def cited(sources: Register, citations: Iterable[Citation]) -> list[dict[str, Any]]:
    return [
        {
            "source": sources.entries[item.source_id].source.to_dict(),
            "basis": "STATED",
            "locator": item.locator.to_dict(),
        }
        for item in citations
    ]


def subject_key(subject: Mapping[str, Any]) -> str:
    return f"{subject['type']}/{subject['id']}"


class _Writer:
    def __init__(self, document: Mapping[str, Any], at: str) -> None:
        self.log = ClaimLog(document)
        self.at = at
        self.project: str = document["project"]
        self.entries: list[dict[str, Any]] = list(document["entries"])
        read = read_log(FORMAT, document)
        self._previous = read[-1].digest if read else None
        self.current = {node.body["claim_id"]: node for node in self.log.claims(at)}
        self.digests = {name: node.digest for name, node in self.current.items()}

    def add(self, kind: str, body: Mapping[str, Any]) -> None:
        entry = {"kind": kind, "at": self.at, "previous": self._previous, "body": dict(body)}
        self._previous = entry_digest(FORMAT, self.project, entry)
        self.entries.append(entry)

    def dispute(self, digest: str, reason: str) -> bool:
        """Record a doubt once. Whoever settles it is not asked the same again."""
        if any(
            entry.body["target"] == digest and entry.body["reason_code"] == reason
            for entry in self.log.entries("status", self.at)
        ):
            return False
        self.add(
            "status",
            {"target": digest, "state": "disputed", "reason_code": reason, "receipt": None},
        )
        return True

    def doubts(self, node: Node) -> str | None:
        """Why this revision was ever doubted. Whether that was settled needs receipts."""
        reasons = [
            entry.body["reason_code"]
            for entry in self.log.entries("status", self.at)
            if entry.body["target"] == node.digest and entry.body["state"] != "resolved"
        ]
        if reasons:
            return str(reasons[-1])
        against = self.log.into(node, self.at, "contradicts", "disputes")
        failed = any(
            attempt.source.body["finding"] == "negative"
            for support in self.log.into(node, self.at, "supports")
            for attempt in self.log.into(support.source, self.at, "reproduces")
        )
        return ClaimsReason.CLAIMS_CONTRADICTED.value if against or failed else None

    def parents(self, node: Node, covers: frozenset[str]) -> set[str]:
        """What this revision rests on, without links that others added to other subjects."""
        return {
            link.target.digest
            for link in self.log.out_of(node, self.at, "derived_from")
            if subject_key(link.target.body["subject"]) in covers
        }


def _ordered(drafts: Iterable[Draft]) -> list[Draft]:
    """Premises first, so that each claim can name the revision it rests on."""
    waiting = {draft.claim_id: draft for draft in drafts}
    done: list[Draft] = []
    while waiting:
        ready = [d for d in waiting.values() if not waiting.keys() & set(d.rests_on)]
        if not ready:
            raise OcError(ClaimsReason.CLAIMS_CYCLE, "a claim would rest on itself")
        for draft in ready:
            done.append(waiting.pop(draft.claim_id))
    return done


def extend(
    document: Mapping[str, Any], export: Export, at: str, valid_until: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The graph with what the record states now, and a report of what changed.

    Exporting an unchanged record again adds nothing. A changed statement, or one
    that rests on a changed statement, becomes a new revision.
    """
    parse_time(at, "at")
    parse_time(valid_until, "valid_until")
    graph = _Writer(document, at)
    if document["entries"] and document["entries"][-1]["at"] > at:
        raise OcError(ClaimsReason.CLAIMS_LOG_BROKEN, "the graph already holds later entries")
    changes: dict[str, list[str]] = {k: [] for k in ("added", "revised", "unchanged", "disputed")}
    for draft in _ordered(export.drafts):
        name, before = draft.claim_id, graph.current.get(draft.claim_id)
        body = {
            "claim_id": name,
            "revision": 1,
            "previous_revision": None,
            "valid_from": at,
            "valid_until": valid_until,
            **draft.content,
        }
        rests_on = {graph.digests[parent] for parent in draft.rests_on}
        doubt = None if draft.disputed is None else draft.disputed.value
        if before is not None:
            if before.body["subject"] != body["subject"]:
                raise OcError(Reason.DUPLICATE_ID, "the graph uses this claim ID for another thing")
            differs = {k for k in body if before.body[k] != body[k]} - _NOT_COMPARED
            if not differs and graph.parents(before, export.covers) == rests_on:
                changes["unchanged"].append(name)
                if doubt is not None and graph.dispute(before.digest, doubt):
                    changes["disputed"].append(name)
                continue
            body |= {"revision": before.body["revision"] + 1, "previous_revision": before.digest}
            if differs <= {"valid_until"}:
                body["nature"] = before.body["nature"]
            # A new revision starts without a history. A doubt must not vanish with it.
            doubt = doubt or graph.doubts(before)
        changes["added" if before is None else "revised"].append(name)
        graph.add("claim", body)
        digest = graph.digests[name] = claim_digest(body)
        for parent in sorted(rests_on):
            graph.add("edge", {"relation": "derived_from", "source": digest, "target": parent})
        if doubt is not None:
            graph.dispute(digest, doubt)
            changes["disputed"].append(name)
    drafted = {draft.claim_id for draft in export.drafts}
    for name, node in graph.current.items():
        if (
            name not in drafted
            and subject_key(node.body["subject"]) in export.covers
            and graph.dispute(node.digest, SystemsReason.SYSTEMS_NO_LONGER_STATED)
        ):
            changes["disputed"].append(name)
    result = {**document, "entries": graph.entries}
    ClaimLog(result)
    report = {
        "schema_version": "1.0",
        "at": at,
        **{key: sorted(names) for key, names in changes.items()},
        "omitted": [{"item": o.item, "reason_code": o.reason.value} for o in export.omitted],
    }
    validate(report, REPORT)
    return result, report


def configure_graph(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--at", required=True, metavar="UTC", help="when the claims are recorded")
    parser.add_argument("--valid-until", required=True, metavar="UTC")
    parser.add_argument("--onto", type=Path, metavar="GRAPH", help="claim graph to extend")
    parser.add_argument(
        "--report", action="store_true", help="print what would change, not the graph"
    )


def run_graph(args: argparse.Namespace, export: Export) -> int:
    before = new_graph() if args.onto is None else load_file(args.onto)
    graph, report = extend(before, export, args.at, args.valid_until)
    emit(report if args.report else graph)
    return OK
