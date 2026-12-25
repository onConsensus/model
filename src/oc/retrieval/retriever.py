"""Finds permitted text for a task. Rights are decided before anything is ranked."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

from oc.core.canonical import digest_bytes, digest_object
from oc.core.contracts import (
    SCHEMA_VERSION,
    Decision,
    HumanAction,
    Outcome,
    Receipt,
    SourceRef,
    Status,
    Task,
    Unknown,
    Usage,
)
from oc.core.errors import OcError, Reason
from oc.core.interfaces import (
    Action,
    EventSink,
    RepositoryIndex,
    RetrievalHit,
    RetrievalResult,
    RightsEvaluator,
)
from oc.retrieval.gate import Gate
from oc.retrieval.ranking import Embedder, Reranker, bm25, cosine, fuse
from oc.retrieval.reasons import RetrievalReason as R
from oc.retrieval.store import Chunk, Document, Store, tokens

TOOL = "retrieve"
MAX_LIMIT = 100
MAX_QUERY = 2000
_RERANKED = 50
_DENIALS = frozenset({Reason.RIGHTS_DENIED.value, R.RETRIEVAL_WITHDRAWN.value})

# Where a chunk is. It orders ties the same way whatever the insertion order was.
Place = tuple[str, str, str, str, int]


class CounterEvidence(Protocol):
    """Implemented by `oc.claims.trace.ClaimGraph` (#7)."""

    def contradicting_sources(self, source_digest: str, as_of: str) -> tuple[str, ...]: ...


@dataclass(frozen=True, slots=True)
class Item:
    """A permitted chunk, under the name the task uses for its source."""

    source: SourceRef
    document: Document
    chunk: Chunk
    decision_digest: str

    @property
    def place(self) -> Place:
        source = self.source
        return (
            source.repository,
            source.path,
            source.revision,
            source.digest,
            self.chunk.locator.start_line,
        )


@dataclass(frozen=True, slots=True)
class Found:
    """One retrieval, with what is needed to explain and to invalidate it."""

    task: Task
    query_digest: str
    result: RetrievalResult
    roles: tuple[str, ...]
    methods: tuple[tuple[str, ...], ...]
    parents: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        body = {
            "schema_version": SCHEMA_VERSION,
            "task_digest": self.task.digest,
            "query_digest": self.query_digest,
            "hits": [
                {
                    "rank": hit.rank,
                    "role": role,
                    "source": hit.source.to_dict(),
                    "locator": hit.locator.to_dict(),
                    "methods": list(methods),
                }
                for hit, role, methods in zip(
                    self.result.hits, self.roles, self.methods, strict=True
                )
            ],
            "exclusion_codes": list(self.result.exclusion_codes),
            "generation": self.result.generation,
            "lineage": {
                "policy_revision": self.task.policy_revision,
                "sources": list(self.parents),
            },
        }
        return body | {"response_digest": digest_object("retrieval.response", body)}

    def receipt(self, version: str) -> Receipt:
        """ANSWERED means that permitted text was found, not that it settles anything."""
        codes = set(self.result.exclusion_codes)
        blocking = codes & {R.RETRIEVAL_COUNTEREVIDENCE_INCOMPLETE.value}
        if not self.result.hits:
            blocking = codes | {Reason.EVIDENCE_MISSING.value}
        status = Status.NO_DECISION if blocking else Status.ANSWERED
        if not self.result.hits and codes and codes <= _DENIALS:
            status = Status.DENIED
        evidence = {hit.source.source_id: hit.source for hit in self.result.hits}
        return Receipt.for_task(
            self.task,
            status=status,
            producer_id="oc.retrieval",
            producer_version=version,
            evidence_refs=tuple(evidence[name] for name in sorted(evidence)),
            decisions=(
                Decision(
                    check="retrieval",
                    subject_digest=self.query_digest,
                    policy_revision=self.task.policy_revision,
                    as_of=self.task.as_of,
                    outcome=Outcome.UNKNOWN if blocking else Outcome.PASS,
                    reason_codes=tuple(sorted(blocking)),
                    decided_by="oc.retrieval",
                ),
            ),
            unknowns=tuple(Unknown(code, "the listed sources") for code in sorted(codes)),
            usage=Usage(tool_calls=1),
            next_human_action=_next_action(blocking),
        )


@dataclass(frozen=True, slots=True)
class _Scope:
    gate: Gate
    items: dict[Place, Item]
    codes: set[str]
    generation: str


@dataclass(slots=True)
class LocalRetriever:
    """Implements `oc.core.interfaces.Retriever` over a local store.

    `indexes` maps a repository to an exact-revision index (#4). When one covers
    a source that is asked for by name, the bytes there must be the indexed ones.
    """

    store: Store
    rights: RightsEvaluator
    claims: CounterEvidence | None = None
    indexes: Mapping[str, RepositoryIndex] = field(default_factory=dict)
    embedder: Embedder | None = None
    reranker: Reranker | None = None
    events: EventSink | None = None

    def __post_init__(self) -> None:
        for model in (self.embedder, self.reranker):
            if model is not None and model.hosted:
                raise OcError(R.RETRIEVAL_HOSTED_REFUSED, "only local models may see source text")

    def retrieve(self, task: Task, query: str, limit: int) -> RetrievalResult:
        return self.find(task, query, limit).result

    def find(self, task: Task, query: str, limit: int) -> Found:
        if not query.strip() or len(query) > MAX_QUERY or not 1 <= limit <= MAX_LIMIT:
            raise OcError(R.RETRIEVAL_QUERY_INVALID, "the query or the limit is out of range")
        scope = self._scope(task)
        codes = set(scope.codes)
        ranked = self._ranked(task, query, scope, codes)
        chosen = [(place, "result", methods) for place, methods in ranked[:limit]]
        if scope.items and not ranked:
            codes.add(R.RETRIEVAL_NO_MATCH.value)
        chosen += self._counterevidence(task, scope, ranked, chosen, codes)

        # Decide again just before release: a withdrawal may have come in between.
        current = self._scope(task)
        if current.generation != scope.generation:
            raise OcError(Reason.EVIDENCE_STALE, "the permitted sources changed; ask again")
        hits = tuple(
            RetrievalHit(scope.items[place].source, scope.items[place].chunk.locator, rank)
            for rank, (place, _, _) in enumerate(chosen, start=1)
        )
        found = Found(
            task=task,
            query_digest=digest_object("retrieval.query", query),
            result=RetrievalResult(hits, tuple(sorted(codes)), scope.generation),
            roles=tuple(role for _, role, _ in chosen),
            methods=tuple(methods for _, _, methods in chosen),
            parents=tuple(sorted({hit.source.digest for hit in hits})),
        )
        if self.events is not None:
            self.events.record(
                {
                    "event": "retrieval.completed",
                    "task_digest": task.digest,
                    "response_digest": found.to_dict()["response_digest"],
                    "sources": list(found.parents),
                    "codes": list(found.result.exclusion_codes),
                }
            )
        return found

    def texts(
        self, task: Task, hits: Sequence[RetrievalHit], *, hosted: bool = False
    ) -> tuple[str, ...]:
        """The text of earlier hits, if each may still be used now.

        `hosted` asks for text that will be sent to a hosted model, which needs
        its own permission. One refusal refuses the whole request.
        """
        scope = self._scope(task)
        items = {(item.source, item.chunk.locator): item for item in scope.items.values()}
        released = []
        for hit in hits:
            item = items.get((hit.source, hit.locator))
            if item is None:
                raise OcError(Reason.RIGHTS_DENIED, "a hit may not be used for this task now")
            if hosted:
                refusal = scope.gate.check(
                    item.document.source, hit.locator, Action.TRANSFER_HOSTED
                ).refusal
                if refusal is not None:
                    raise OcError(refusal, "this text may not leave the machine")
            released.append(self.store.text(item.chunk))
        return tuple(released)

    # Which chunks may be used ----------------------------------------------

    def _scope(self, task: Task) -> _Scope:
        if TOOL not in task.requested_tools:
            raise OcError(Reason.TOOL_NOT_REQUESTED, "the task does not ask for retrieval")
        if task.budget.max_tool_calls < 1:
            raise OcError(Reason.BUDGET_EXCEEDED, "the task allows no tool call")
        if task.project != self.store.project:
            raise OcError(Reason.PROJECT_MISMATCH, "the index belongs to another project")
        gate = Gate(self.rights, task.policy_revision, task.actor_role, task.as_of)
        items: dict[Place, Item] = {}
        codes: set[str] = set()
        for source in task.source_refs:
            found, refusals = self._permitted(source, gate, task.purpose)
            codes |= refusals
            items.update((item.place, item) for item in found)
        generation = digest_object(
            "retrieval.generation",
            {
                "policy_revision": task.policy_revision,
                "chunks": [
                    [*place, items[place].chunk.locator.span_digest] for place in sorted(items)
                ],
            },
        )
        return _Scope(gate, items, codes, generation)

    def _permitted(
        self, source: SourceRef, gate: Gate, purpose: str
    ) -> tuple[list[Item], set[str]]:
        if self.store.withdrawn(source.digest):
            return [], {R.RETRIEVAL_WITHDRAWN.value}
        document = self.store.document(source)
        if document is None:
            # Say that another version exists only to someone who may read it.
            known = any(
                self.store.refusal(other, gate) is None for other in self.store.versions(source)
            )
            if known:
                return [], {R.RETRIEVAL_REVISION_STALE.value}
            # Judged from the task's own reference, so it says nothing about the index.
            refusal = gate.check(source, None, Action.RETRIEVE_LOCAL).refusal
            return [], {(refusal or R.RETRIEVAL_NOT_INDEXED).value}
        # The stored source under the task's name: a task cannot declare another
        # kind for it, or a lower sensitivity.
        named = replace(document.source, source_id=source.source_id)
        items, codes = [], set()
        for chunk in self.store.chunks(document):
            verdict = gate.check(document.source, chunk.locator, Action.RETRIEVE_LOCAL)
            if verdict.refusal is None:
                items.append(Item(named, document, chunk, verdict.decision_digest))
            else:
                codes.add(verdict.refusal.value)
        if not items:
            return [], codes
        if document.recorded_at > gate.as_of:
            return [], {R.RETRIEVAL_NOT_YET_RECORDED.value}
        if document.superseded_at is not None and document.superseded_at <= gate.as_of:
            return [], {R.RETRIEVAL_SUPERSEDED.value}
        if purpose not in document.purposes:
            return [], {R.RETRIEVAL_PURPOSE.value}
        return items, codes

    # Ranking ---------------------------------------------------------------

    def _ranked(
        self, task: Task, query: str, scope: _Scope, codes: set[str]
    ) -> list[tuple[Place, tuple[str, ...]]]:
        exact = self._exact(query, scope, codes)
        key = digest_object(
            "retrieval.ranking",
            {
                "query": query,
                "project": task.project,
                "purpose": task.purpose,
                "audience": scope.gate.audience,
                "as_of": task.as_of,
                "generation": scope.generation,
                "decisions": [scope.items[place].decision_digest for place in sorted(scope.items)],
                "names": sorted({item.source.source_id for item in scope.items.values()}),
                "exact": exact,
                "embedder": self.embedder.model_id if self.embedder else None,
                "reranker": self.reranker.model_id if self.reranker else None,
            },
        )
        places = sorted(scope.items)
        cached = self.store.get_derived(key, scope.gate)
        if cached is not None:
            return [(places[position], tuple(methods)) for position, methods in cached]

        failures: set[str] = set()
        ranked = self._rank(query, scope, exact, failures)
        codes |= failures
        # An answer without its usual models is not kept, nor one whose sources have
        # just been withdrawn. `find` then sees the change and refuses.
        gone = any(self.store.withdrawn(place[3]) for place in places)
        if places and not failures and not gone:
            self.store.put_derived(
                key,
                "retrieval.ranking",
                [[places.index(place), list(methods)] for place, methods in ranked],
                {item.source.digest for item in scope.items.values()},
                task.policy_revision,
            )
        return ranked

    def _rank(
        self, query: str, scope: _Scope, exact: list[str], failures: set[str]
    ) -> list[tuple[Place, tuple[str, ...]]]:
        items = scope.items
        terms = tokens(query)
        found: dict[str, set[int]] = {
            partition: self.store.matching(partition, terms)
            for partition in {item.chunk.partition for item in items.values()}
        }
        matching = {
            place: self.store.text(item.chunk)
            for place, item in items.items()
            if item.chunk.id in found[item.chunk.partition]
        }
        lengths = {place: item.chunk.tokens for place, item in items.items()}
        lexical = bm25(terms, matching, lengths)
        vector = self._vector(query, scope, failures)
        order = self._rerank(query, items, fuse([lexical, vector]), failures)

        # What was asked for by name comes first, at its best matching lines.
        first: list[Place] = []
        for digest in exact:
            own = [place for place in items if place[3] == digest]
            for document in sorted({place[:4] for place in own}):
                lines = [place for place in order if place[:4] == document]
                first.append(lines[0] if lines else min(p for p in own if p[:4] == document))
        by_method = {"exact": set(first), "lexical": set(lexical), "vector": set(vector)}
        return [
            (place, tuple(name for name, members in by_method.items() if place in members))
            for place in dict.fromkeys(first + order)
        ]

    def _exact(self, query: str, scope: _Scope, codes: set[str]) -> list[str]:
        """Digests of sources the query names by path, file name, ID or digest."""
        named = list(dict.fromkeys([query.strip(), *query.split()]))
        found: dict[str, int] = {}  # a source's place in the query
        documents = {place[:4]: scope.items[place] for place in sorted(scope.items)}
        for item in documents.values():
            source = item.source
            names = {source.path, source.path.rpartition("/")[2], source.source_id, source.digest}
            position = next((n for n, name in enumerate(named) if name in names), None)
            if position is None:
                continue
            if self._differs(source):
                # The repository no longer has these bytes at this revision.
                for place in [p for p in scope.items if p[:4] == item.place[:4]]:
                    del scope.items[place]
                codes.add(Reason.EVIDENCE_STALE.value)
            else:
                found[source.digest] = min(position, found.get(source.digest, position))
        return sorted(found, key=lambda digest: (found[digest], digest))

    def _differs(self, source: SourceRef) -> bool:
        index = self.indexes.get(source.repository)
        if index is None or index.revision != source.revision:
            return False
        if source.path not in {file.path for file in index.files()}:
            return True
        return digest_bytes(index.read(source.path)) != source.digest

    def _vector(self, query: str, scope: _Scope, failures: set[str]) -> list[Place]:
        model = self.embedder
        if model is None:
            return []
        vectors: dict[Place, Sequence[float]] = {}
        missing: list[Place] = []
        for place, item in scope.items.items():
            span = item.chunk.locator
            if scope.gate.check(item.document.source, span, Action.EMBED).refusal is not None:
                continue
            known = self.store.vector(item.chunk, model.model_id)
            if known is None:
                missing.append(place)
            else:
                vectors[place] = known
        if not missing and not vectors:
            return []
        try:
            texts = [query, *(self.store.text(scope.items[place].chunk) for place in missing)]
            made = [tuple(float(part) for part in vector) for vector in model.embed(texts)]
            if len(made) != len(texts) or not _usable([*made, *vectors.values()]):
                raise ValueError
        except OcError:
            raise
        except Exception:  # noqa: BLE001 - whatever a model raises, words still work
            failures.add(R.RETRIEVAL_VECTOR_UNAVAILABLE.value)
            return []
        for place, vector in zip(missing, made[1:], strict=True):
            self.store.put_vector(scope.items[place].chunk, model.model_id, vector)
            vectors[place] = vector
        return cosine(made[0], vectors, model.minimum)

    def _rerank(
        self, query: str, items: Mapping[Place, Item], order: list[Place], failures: set[str]
    ) -> list[Place]:
        if self.reranker is None or not order:
            return order
        head = order[:_RERANKED]
        texts = [self.store.text(items[place].chunk) for place in head]
        try:
            positions = list(self.reranker.rerank(query, texts))
            if sorted(positions) != list(range(len(head))):
                raise ValueError
        except Exception:  # noqa: BLE001 - keep the order there was
            failures.add(R.RETRIEVAL_RERANK_UNAVAILABLE.value)
            return order
        return [head[position] for position in positions] + order[_RERANKED:]

    # Evidence against ------------------------------------------------------

    def _counterevidence(
        self,
        task: Task,
        scope: _Scope,
        ranked: list[tuple[Place, tuple[str, ...]]],
        chosen: list[tuple[Place, str, tuple[str, ...]]],
        codes: set[str],
    ) -> list[tuple[Place, str, tuple[str, ...]]]:
        """Known contradictions of the results, which the limit must not cut off.

        One that this task cannot use is reported by a code that names nothing.
        """
        if self.claims is None:
            return []
        shown = {place[3] for place, _, _ in chosen}
        wanted = {
            digest
            for source in sorted(shown)
            for digest in self.claims.contradicting_sources(source, task.as_of)
        } - shown
        added: list[tuple[Place, str, tuple[str, ...]]] = []
        for digest in sorted(wanted):
            own = [place for place, _ in ranked if place[3] == digest]
            own = own or sorted(place for place in scope.items if place[3] == digest)
            if own:
                added.append((own[0], "counterevidence", ("claims",)))
            else:
                codes.add(R.RETRIEVAL_COUNTEREVIDENCE_INCOMPLETE.value)
        return added


def _next_action(blocking: set[str]) -> HumanAction:
    codes = tuple(sorted(blocking))
    if not codes:
        return HumanAction("editor", "REVIEW_RESULTS")
    if any(code.startswith(("RIGHTS_", "POLICY_")) for code in codes):
        return HumanAction("release_owner", "RESOLVE_RIGHTS", codes)
    return HumanAction("author", "SUPPLY_EVIDENCE", codes)


def _usable(vectors: Sequence[Sequence[float]]) -> bool:
    """One size, and finite: anything else cannot be compared."""
    sizes = {len(vector) for vector in vectors}
    return (
        len(sizes) == 1
        and 0 not in sizes
        and all(math.isfinite(part) for vector in vectors for part in vector)
    )
