"""The recorded graph: immutable nodes, typed edges and their history."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from oc.claims.reasons import ClaimsReason as R
from oc.core.canonical import digest_object
from oc.core.contracts import Locator, SourceRef, parse_time
from oc.core.errors import OcError, Reason
from oc.review.log import Entry, LogFormat, append_entry, empty_log, read_log

FORMAT = LogFormat("claims", "graph", R.CLAIMS_LOG_BROKEN)

# Which kinds of node a relation may join, as (source, target).
RELATIONS: Mapping[str, frozenset[tuple[str, str]]] = {
    "supports": frozenset({("evidence", "claim")}),
    "contradicts": frozenset({("evidence", "claim"), ("claim", "claim")}),
    "disputes": frozenset({("evidence", "claim"), ("claim", "claim")}),
    "derived_from": frozenset({("claim", "claim")}),
    "supersedes": frozenset({("claim", "claim")}),
    "reproduces": frozenset({("evidence", "evidence")}),
}


def claim_digest(body: Mapping[str, Any]) -> str:
    """Names one revision. Review decisions about a claim name this digest."""
    return digest_object("claims.claim", dict(body))


def evidence_digest(body: Mapping[str, Any]) -> str:
    return digest_object("claims.evidence", dict(body))


@dataclass(frozen=True, slots=True)
class Node:
    digest: str
    kind: str
    at: str
    body: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class Link:
    relation: str
    source: Node
    target: Node
    at: str
    index: int  # position in the log: two entries can share a second


def _invalid(code: R, detail: str, entry: Entry) -> OcError:
    return OcError(code, detail, where=f"/entries/{entry.index}/body")


class ClaimLog:
    """A validated graph. Every reading method takes the time to read it at."""

    def __init__(self, document: Any) -> None:
        self._entries = read_log(FORMAT, document)
        self.project: str = document["project"]
        self._nodes: dict[str, Node] = {}
        self._links: list[Link] = []
        self._latest: dict[str, Node] = {}
        self._evidence_ids: set[str] = set()
        self._runs: set[tuple[str, str, str]] = set()
        # Claim to claim, by ID: revising a claim must not hide circular reasoning.
        self._reach: dict[str, dict[str, set[str]]] = {"derived_from": {}, "supersedes": {}}
        for entry in self._entries:
            getattr(self, f"_add_{entry.kind}")(entry)

    # Building --------------------------------------------------------------

    def _source(self, entry: Entry, data: Mapping[str, Any]) -> None:
        if SourceRef.from_dict(data).project != self.project:
            raise _invalid(R.CLAIMS_REFERENCE_UNKNOWN, "a source is another project's", entry)

    def _add_claim(self, entry: Entry) -> None:
        body = entry.body
        before = self._latest.get(body["claim_id"])
        expected = (before.body["revision"] + 1, before.digest) if before else (1, None)
        if (body["revision"], body["previous_revision"]) != expected:
            raise _invalid(R.CLAIMS_REVISION_INVALID, "does not follow the last revision", entry)
        if parse_time(body["valid_from"]) >= parse_time(body["valid_until"]):
            raise _invalid(R.CLAIMS_REVISION_INVALID, "validity ends before it starts", entry)
        for item in body["sources"]:
            self._source(entry, item["source"])
            Locator.from_dict(item["locator"])
        node = Node(claim_digest(body), "claim", entry.at, body)
        self._nodes[node.digest] = self._latest[body["claim_id"]] = node

    def _add_evidence(self, entry: Entry) -> None:
        body = entry.body
        self._source(entry, body["source"])
        parse_time(body["valid_until"])
        run = (body["package_id"], body["run_id"], body["result_digest"])
        if body["evidence_id"] in self._evidence_ids or run in self._runs:
            # One result under two names would look like two results.
            raise _invalid_duplicate(entry)
        self._evidence_ids.add(body["evidence_id"])
        self._runs.add(run)
        node = Node(evidence_digest(body), "evidence", entry.at, body)
        self._nodes[node.digest] = node

    def _node(self, entry: Entry, digest: str) -> Node:
        node = self._nodes.get(digest)
        if node is None:
            raise _invalid(R.CLAIMS_REFERENCE_UNKNOWN, "names a node not recorded before", entry)
        return node

    def _add_edge(self, entry: Entry) -> None:
        relation = entry.body["relation"]
        source, target = (self._node(entry, entry.body[end]) for end in ("source", "target"))
        if (source.kind, target.kind) not in RELATIONS[relation] or source is target:
            raise _invalid(R.CLAIMS_EDGE_INVALID, "this relation cannot join these nodes", entry)
        if relation in self._reach:
            reach = self._reach[relation]
            first, last = source.body["claim_id"], target.body["claim_id"]
            if first == last or self._reaches(reach, last, first):
                raise _invalid(R.CLAIMS_CYCLE, "a claim would rest on itself", entry)
            reach.setdefault(first, set()).add(last)
        self._links.append(Link(relation, source, target, entry.at, entry.index))

    @staticmethod
    def _reaches(reach: Mapping[str, set[str]], start: str, goal: str) -> bool:
        queue, seen = [start], {start}
        while queue:
            for name in reach.get(queue.pop(), ()):
                if name == goal:
                    return True
                if name not in seen:
                    seen.add(name)
                    queue.append(name)
        return False

    def _add_status(self, entry: Entry) -> None:
        self._node(entry, entry.body["target"])

    def _add_publication(self, entry: Entry) -> None:
        self._source(entry, entry.body["source"])
        if self._node(entry, entry.body["claim"]).kind != "claim":
            raise _invalid(R.CLAIMS_REFERENCE_UNKNOWN, "only a claim can be published", entry)

    # Reading ---------------------------------------------------------------

    def entries(self, kind: str, as_of: str) -> Iterator[Entry]:
        return (e for e in self._entries if e.kind == kind and e.at <= as_of)

    def current(self, claim_id: str, as_of: str) -> Node:
        """The revision of this claim in force at `as_of`."""
        parse_time(as_of)
        found = None
        for node in self._nodes.values():
            if node.kind == "claim" and node.at <= as_of and node.body["claim_id"] == claim_id:
                found = node  # nodes are kept in the order they were recorded
        if found is None:
            raise OcError(Reason.CLAIM_UNKNOWN, "no such claim at this time")
        return found

    def claims(self, as_of: str) -> tuple[Node, ...]:
        """The revision in force of every claim."""
        latest = {
            node.body["claim_id"]: node
            for node in self._nodes.values()
            if node.kind == "claim" and node.at <= as_of
        }
        return tuple(latest[name] for name in sorted(latest))

    def into(self, node: Node, as_of: str, *relations: str) -> tuple[Link, ...]:
        """Links that point at `node`, oldest first and without repeats."""
        return self._select(as_of, relations, lambda link: link.target is node)

    def out_of(self, node: Node, as_of: str, *relations: str) -> tuple[Link, ...]:
        return self._select(as_of, relations, lambda link: link.source is node)

    def _select(self, as_of: str, relations: tuple[str, ...], test: Any) -> tuple[Link, ...]:
        found: dict[tuple[str, str, str], Link] = {}
        for link in self._links:
            if link.at <= as_of and link.relation in relations and test(link):
                key = (link.relation, link.source.digest, link.target.digest)
                # A repeated link is new information about when it was asserted.
                found[key] = link
        return tuple(found.values())


def _invalid_duplicate(entry: Entry) -> OcError:
    return OcError(
        Reason.DUPLICATE_ID, "this result is already recorded", where=f"/entries/{entry.index}/body"
    )


def new_graph(project: str = "onconsensus") -> dict[str, Any]:
    return empty_log(project)


def append(document: Mapping[str, Any], kind: str, at: str, body: Mapping[str, Any]) -> Any:
    """A new graph document with one more entry, or a refusal."""
    extended = append_entry(FORMAT, document, kind, at, body)
    ClaimLog(extended)
    return extended
