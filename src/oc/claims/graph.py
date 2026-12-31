"""The recorded graph: immutable nodes, typed edges and their history."""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from types import MappingProxyType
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
    return digest_object("claims.claim", _plain(body))


def assumption_digest(assumption: Mapping[str, Any]) -> str:
    """Bind the identity and wording of a premise independently of its assessed state."""
    return digest_object(
        "claims.assumption",
        {"id": assumption["assumption_id"], "statement": assumption["statement"]},
    )


def evidence_digest(body: Mapping[str, Any]) -> str:
    return digest_object("claims.evidence", _plain(body))


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    return value


def _plain(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


@dataclass(frozen=True, slots=True)
class Node:
    digest: str
    kind: str
    at: str
    data: Mapping[str, Any]
    index: int

    @property
    def body(self) -> dict[str, Any]:
        """A detached JSON-shaped revision for readers and exporters."""
        return self.to_dict()

    def to_dict(self) -> dict[str, Any]:
        return {key: _plain(value) for key, value in self.data.items()}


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

    def __init__(self, document: Any, *, expected_head: str | None = None) -> None:
        entries = read_log(FORMAT, document)
        self.head = entries[-1].digest if entries else None
        if expected_head is not None and expected_head != self.head:
            raise OcError(R.CLAIMS_LOG_BROKEN, "the graph does not match the pinned head")
        self.project: str = document["project"]
        self._nodes: dict[str, Node] = {}
        self._incoming: dict[str, list[Link]] = defaultdict(list)
        self._outgoing: dict[str, list[Link]] = defaultdict(list)
        self._by_kind: dict[str, list[Entry]] = defaultdict(list)
        self._revisions: dict[str, list[Node]] = defaultdict(list)
        self._statuses: dict[str, list[Entry]] = defaultdict(list)
        self._publications: dict[str, list[Entry]] = defaultdict(list)
        self._evidence_ids: set[str] = set()
        self._runs: set[tuple[str, str, str]] = set()
        # Claim to claim, by ID: revising a claim must not hide circular reasoning.
        self._reach: dict[str, dict[str, set[str]]] = {
            "derived_from": {},
            "supersedes": {},
            "reproduces": {},
        }
        for raw in entries:
            entry = Entry(raw.index, raw.kind, raw.at, raw.digest, _freeze(raw.body))
            getattr(self, f"_add_{entry.kind}")(entry)
            self._by_kind[entry.kind].append(entry)

    # Building --------------------------------------------------------------

    def _source(self, entry: Entry, data: Mapping[str, Any]) -> None:
        if SourceRef.from_dict(dict(data)).project != self.project:
            raise _invalid(R.CLAIMS_REFERENCE_UNKNOWN, "a source is another project's", entry)

    def _add_claim(self, entry: Entry) -> None:
        body = entry.body
        revisions = self._revisions[body["claim_id"]]
        expected = (len(revisions) + 1, revisions[-1].digest if revisions else None)
        if (body["revision"], body["previous_revision"]) != expected:
            raise _invalid(R.CLAIMS_REVISION_INVALID, "does not follow the last revision", entry)
        if parse_time(body["valid_from"]) >= parse_time(body["valid_until"]):
            raise _invalid(R.CLAIMS_REVISION_INVALID, "validity ends before it starts", entry)
        identities: dict[str, Mapping[str, Any]] = {}
        for item in body["sources"]:
            source = item["source"]
            self._source(entry, source)
            if identities.setdefault(source["source_id"], source) != source:
                raise _invalid(
                    R.CLAIMS_REFERENCE_UNKNOWN, "a source ID names different sources", entry
                )
            Locator.from_dict(item["locator"])
        assumptions = {item["assumption_id"] for item in body["assumptions"]}
        if len(assumptions) != len(body["assumptions"]):
            raise _invalid(R.CLAIMS_REVISION_INVALID, "a claim repeats an assumption ID", entry)
        node = Node(claim_digest(body), "claim", entry.at, body, entry.index)
        revisions.append(node)
        self._nodes[node.digest] = node

    def _add_evidence(self, entry: Entry) -> None:
        body = entry.body
        self._source(entry, body["source"])
        parse_time(body["valid_until"])
        if body.get("locator") is not None:
            Locator.from_dict(body["locator"])
        run = (body["package_id"], body["run_id"], body["result_digest"])
        if body["evidence_id"] in self._evidence_ids or run in self._runs:
            # One result under two names would look like two results.
            raise _invalid_duplicate(entry)
        self._evidence_ids.add(body["evidence_id"])
        self._runs.add(run)
        node = Node(evidence_digest(body), "evidence", entry.at, body, entry.index)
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
            if relation == "reproduces":
                first, last = source.digest, target.digest
            else:
                first, last = source.data["claim_id"], target.data["claim_id"]
            if first == last or self._reaches(reach, last, first):
                raise _invalid(
                    R.CLAIMS_CYCLE, "a reasoning relationship would rest on itself", entry
                )
            reach.setdefault(first, set()).add(last)
        link = Link(relation, source, target, entry.at, entry.index)
        self._incoming[target.digest].append(link)
        self._outgoing[source.digest].append(link)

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
        node = self._node(entry, entry.body["target"])
        self._statuses[node.digest].append(entry)

    def _add_publication(self, entry: Entry) -> None:
        self._source(entry, entry.body["source"])
        if self._node(entry, entry.body["claim"]).kind != "claim":
            raise _invalid(R.CLAIMS_REFERENCE_UNKNOWN, "only a claim can be published", entry)
        self._publications[entry.body["claim"]].append(entry)

    # Reading ---------------------------------------------------------------

    def entries(self, kind: str, as_of: str) -> Iterator[Entry]:
        return _through(self._by_kind.get(kind, ()), as_of)

    def statuses(
        self, node: Node, as_of: str, *, tick: Callable[[], None] | None = None
    ) -> Iterator[Entry]:
        return _through(self._statuses.get(node.digest, ()), as_of, tick)

    def publications(
        self, node: Node, as_of: str, *, tick: Callable[[], None] | None = None
    ) -> Iterator[Entry]:
        return _through(self._publications.get(node.digest, ()), as_of, tick)

    def current(self, claim_id: str, as_of: str) -> Node:
        """The revision of this claim in force at `as_of`."""
        parse_time(as_of)
        revisions = self._revisions.get(claim_id, [])
        end = bisect_right(revisions, as_of, key=lambda node: node.at)
        if not end:
            raise OcError(Reason.CLAIM_UNKNOWN, "no such claim at this time")
        return revisions[end - 1]

    def revision(self, claim_id: str, digest: str, as_of: str) -> Node:
        """Look up one exact claim revision that was already recorded at `as_of`."""
        parse_time(as_of)
        node = self._nodes.get(digest)
        if (
            node is None
            or node.kind != "claim"
            or node.data["claim_id"] != claim_id
            or node.at > as_of
        ):
            raise OcError(Reason.CLAIM_UNKNOWN, "no such claim revision at this time")
        return node

    def lineage(self, node: Node, *, tick: Callable[[], None] | None = None) -> tuple[Node, ...]:
        """Recorded revisions from the first revision through this node."""
        end = node.data["revision"]
        if tick is not None:
            for _ in range(end):
                tick()
        return tuple(self._revisions[node.data["claim_id"]][:end])

    def in_force_at(self, node: Node, position: int) -> bool:
        """Whether a later revision had already replaced this one in the log."""
        revisions = self._revisions[node.data["claim_id"]]
        next_revision: int = node.data["revision"]
        return next_revision == len(revisions) or revisions[next_revision].index > position

    def claims(self, as_of: str, *, tick: Callable[[], None] | None = None) -> tuple[Node, ...]:
        """The revision in force of every claim."""
        parse_time(as_of)
        found = []
        for name, revisions in sorted(self._revisions.items()):
            if revisions[0].at <= as_of:
                if tick is not None:
                    tick()
                found.append(self.current(name, as_of))
        return tuple(found)

    def into(
        self,
        node: Node,
        as_of: str,
        *relations: str,
        first_assertion: bool = False,
        tick: Callable[[], None] | None = None,
    ) -> tuple[Link, ...]:
        """Links that point at `node`, oldest first and without repeats."""
        return self._select(
            self._incoming.get(node.digest, ()),
            as_of,
            relations,
            first_assertion=first_assertion,
            tick=tick,
        )

    def out_of(
        self, node: Node, as_of: str, *relations: str, tick: Callable[[], None] | None = None
    ) -> tuple[Link, ...]:
        return self._select(self._outgoing.get(node.digest, ()), as_of, relations, tick=tick)

    @staticmethod
    def _select(
        links: Iterable[Link],
        as_of: str,
        relations: tuple[str, ...],
        *,
        first_assertion: bool = False,
        tick: Callable[[], None] | None = None,
    ) -> tuple[Link, ...]:
        found: dict[tuple[str, str, str], Link] = {}
        for link in _through(links, as_of, tick):
            if link.relation in relations:
                key = (link.relation, link.source.digest, link.target.digest)
                # Reasserting a link can reopen an objection.
                if not first_assertion or key not in found:
                    found[key] = link
        return tuple(sorted(found.values(), key=lambda link: link.index))


def _through[T: (Link, Entry)](
    entries: Iterable[T], as_of: str, tick: Callable[[], None] | None = None
) -> Iterator[T]:
    for entry in entries:
        if entry.at > as_of:
            break
        if tick is not None:
            tick()
        yield entry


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
