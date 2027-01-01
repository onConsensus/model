"""Finds permitted text for a task. Rights are decided before anything is ranked."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from oc.core.canonical import digest_bytes, digest_object
from oc.core.contracts import (
    SCHEMA_VERSION,
    Decision,
    HumanAction,
    Locator,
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
from oc.retrieval.counterevidence import (
    CounterEvidence,
    LegacyCounterEvidence,
    Pointer,
    RecordedCounterEvidence,
)
from oc.retrieval.gate import Gate
from oc.retrieval.metadata import Filters, Metadata, identifier, normalized
from oc.retrieval.question import Question, phrase_in, plan
from oc.retrieval.ranking import Embedder, Reranker, bm25, cosine, fuse
from oc.retrieval.reasons import RetrievalReason as R
from oc.retrieval.store import Chunk, Document, Store, document_key, tokens

TOOL = "retrieve"
MAX_LIMIT = 100
MAX_QUERY = 2000
_NO_FILTERS = Filters()
_RERANKED = 50
_DENIALS = frozenset({Reason.RIGHTS_DENIED.value, R.RETRIEVAL_WITHDRAWN.value})

# Where a chunk is. It orders ties the same way whatever the insertion order was.
Place = tuple[str, str, str, str, int]
Ranked = list[tuple[Place, tuple[str, ...]]]


@dataclass(frozen=True, slots=True)
class Item:
    """A permitted chunk, under the name the task uses for its source."""

    source: SourceRef
    document: Document
    chunk: Chunk
    decisions: tuple[str, ...]
    metadata: Metadata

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
class Pick:
    place: Place
    role: str
    methods: tuple[str, ...]
    locator: Locator | None = None
    parent_rank: int | None = None
    relation: str | None = None


@dataclass(frozen=True, slots=True)
class Found:
    """One retrieval, with what is needed to explain and to invalidate it."""

    task: Task
    query_digest: str
    result: RetrievalResult
    roles: tuple[str, ...]
    methods: tuple[tuple[str, ...], ...]
    parents: tuple[str, ...]
    coverage: Mapping[str, Any] | None = None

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
        if self.coverage is not None:
            body["coverage"] = self.coverage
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
    claims: CounterEvidence | LegacyCounterEvidence | None = None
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

    def find(
        self,
        task: Task,
        query: str,
        limit: int,
        *,
        filters: Filters = _NO_FILTERS,
        scientific: bool = False,
        hops: int = 0,
    ) -> Found:
        if (
            not query.strip()
            or len(query) > MAX_QUERY
            or not 1 <= limit <= MAX_LIMIT
            or not 0 <= hops <= 3
            or (hops > 0 and not scientific)
        ):
            raise OcError(R.RETRIEVAL_QUERY_INVALID, "the query or the limit is out of range")
        scope = self._scope(task, filters.revision)
        codes = set(scope.codes)
        searchable = replace(
            scope,
            items={
                place: item for place, item in scope.items.items() if filters.matches(item.metadata)
            },
        )
        question = plan(query, filters.domain) if scientific else None
        ranked = self._ranked(task, query, searchable, codes, question)
        chosen = [Pick(place, "result", methods) for place, methods in ranked[:limit]]
        if scope.items and not ranked:
            codes.add(R.RETRIEVAL_NO_MATCH.value)
        related, gaps = self._related(scope, chosen, hops, limit)
        chosen += related
        chosen += self._counterevidence(task, scope, ranked, chosen, codes)

        # Decide again just before release: a withdrawal may have come in between.
        current = self._scope(task, filters.revision)
        if current.generation != scope.generation:
            raise OcError(Reason.EVIDENCE_STALE, "the permitted sources changed; ask again")
        hits = tuple(
            RetrievalHit(scope.items[pick.place].source, self._locator(scope, pick), rank)
            for rank, pick in enumerate(chosen, start=1)
        )
        found = Found(
            task=task,
            query_digest=digest_object(
                "retrieval.query",
                {
                    "text": query,
                    "filters": {
                        "revision": filters.revision,
                        "domain": filters.domain,
                        "methodology": filters.methodology,
                        "assumptions": filters.assumptions,
                        "evidence_status": filters.evidence_status,
                    },
                }
                | ({"scientific": True, "hops": hops} if scientific else {}),
            ),
            result=RetrievalResult(hits, tuple(sorted(codes)), scope.generation),
            roles=tuple(pick.role for pick in chosen),
            methods=tuple(pick.methods for pick in chosen),
            parents=tuple(sorted({hit.source.digest for hit in hits})),
            coverage=self._coverage(question, scope, chosen, hops, gaps, codes)
            if question
            else None,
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
        items: dict[SourceRef, list[Item]] = {}
        for item in scope.items.values():
            items.setdefault(item.source, []).append(item)
        released = []
        for hit in hits:
            own = items.get(hit.source, [])
            data = self._span(scope.gate, own, hit.locator)
            if data is None:
                raise OcError(Reason.RIGHTS_DENIED, "a hit may not be used for this task now")
            if hosted:
                refusal = scope.gate.check(
                    own[0].document.source, hit.locator, Action.TRANSFER_HOSTED
                ).refusal
                if refusal is not None:
                    raise OcError(refusal, "this text may not leave the machine")
            released.append(data.decode())
        if self._scope(task).generation != scope.generation:
            raise OcError(Reason.EVIDENCE_STALE, "the permitted sources changed; ask again")
        if hosted and any(
            scope.gate.check(
                items[hit.source][0].document.source, hit.locator, Action.TRANSFER_HOSTED
            ).refusal
            is not None
            for hit in hits
        ):
            raise OcError(Reason.RIGHTS_DENIED, "this text may not leave the machine")
        return tuple(released)

    def context(self, found: Found, max_bytes: int) -> dict[str, Any]:
        """Reauthorize complete evidence spans and mark them as untrusted data."""
        if not 1 <= max_bytes <= 1_000_000:
            raise OcError(R.RETRIEVAL_QUERY_INVALID, "context byte budget is out of range")
        texts = self.texts(found.task, found.result.hits)
        passages = []
        remaining = max_bytes
        for hit, role, text in zip(found.result.hits, found.roles, texts, strict=True):
            length = len(text.encode())
            if length > remaining:
                continue
            remaining -= length
            passages.append(
                {
                    "rank": hit.rank,
                    "role": role,
                    "source": hit.source.to_dict(),
                    "locator": hit.locator.to_dict(),
                    "text": text,
                    "trust": "untrusted_data",
                }
            )
        return {
            "response_digest": found.to_dict()["response_digest"],
            "passages": passages,
            "omitted_for_budget": len(texts) - len(passages),
            "text_bytes": max_bytes - remaining,
        }

    def read_locator(self, task: Task, source: SourceRef, locator: Locator) -> bytes:
        """Verify and read a cited line span from an exact held source."""
        scope = self._scope(task)
        key = document_key(source)
        own = [item for item in scope.items.values() if item.document.key == key]
        data = self._span(scope.gate, own, locator)
        if data is None:
            raise OcError(Reason.EVIDENCE_MISSING, "the exact locator could not be verified")
        current = self._scope(task)
        if current.generation != scope.generation or self._span(current.gate, own, locator) != data:
            raise OcError(Reason.EVIDENCE_STALE, "the permitted sources changed; ask again")
        return data

    def _span(self, gate: Gate, items: Sequence[Item], locator: Locator) -> bytes | None:
        if (
            not items
            or locator.start_line < 1
            or locator.end_line < locator.start_line
            or self.store.withdrawn(items[0].source.digest)
        ):
            return None
        source = items[0].document.source
        if any(
            gate.check(source, locator, action).refusal is not None
            for action in (Action.STORE, Action.INDEX, Action.RETRIEVE_LOCAL)
        ):
            return None
        next_line = locator.start_line
        fragments = []
        for item in sorted(items, key=lambda item: item.chunk.locator.start_line):
            span = item.chunk.locator
            if span.end_line < next_line:
                continue
            if span.start_line > next_line:
                break
            end = min(span.end_line, locator.end_line)
            lines = self.store.text(item.chunk).encode().split(b"\n")
            fragments.extend(lines[next_line - span.start_line : end - span.start_line + 1])
            if end == locator.end_line:
                data = b"\n".join(fragments)
                return data if digest_bytes(data) == locator.span_digest else None
            next_line = end + 1
        return None

    # Which chunks may be used ----------------------------------------------

    def _scope(self, task: Task, revision: str | None = None) -> _Scope:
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
            if revision is not None and source.revision != revision:
                continue
            found, refusals = self._permitted(source, gate, task.purpose)
            codes.update(refusals)
            items.update((item.place, item) for item in found)
        generation = digest_object(
            "retrieval.generation",
            {
                "policy_revision": task.policy_revision,
                "chunks": [
                    [
                        *place,
                        item.chunk.locator.span_digest,
                        item.source.to_dict(),
                        item.document.superseded_at,
                        item.decisions,
                        item.metadata.to_dict(),
                    ]
                    for place, item in sorted(items.items())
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
                purpose in other.purposes and self.store.refusal(other, gate) is None
                for other in self.store.versions(source)
            )
            if known:
                return [], {R.RETRIEVAL_REVISION_STALE.value}
            # Judged from the task's own reference, so it says nothing about the index.
            refusal = gate.check(source, None, Action.RETRIEVE_LOCAL).refusal
            return [], {(refusal or R.RETRIEVAL_NOT_INDEXED).value}
        # The stored source under the task's name: a task cannot declare another
        # kind for it, or a lower sensitivity.
        named = replace(document.source, source_id=source.source_id)
        actions = (Action.RETRIEVE_LOCAL, Action.STORE, Action.INDEX)
        metadata = Metadata()
        if document.metadata != metadata and all(
            gate.check(document.source, None, action).refusal is None for action in actions
        ):
            metadata = document.metadata
        items, codes = [], set()
        for chunk in self.store.chunks(document):
            decisions = [gate.check(document.source, chunk.locator, action) for action in actions]
            refused = {
                verdict.refusal.value for verdict in decisions if verdict.refusal is not None
            }
            if refused:
                codes.update(refused)
                continue
            bound = tuple(verdict.decision_digest for verdict in decisions)
            if self.embedder is not None or self.reranker is not None:
                embed = gate.check(document.source, chunk.locator, Action.EMBED)
                bound += (embed.decision_digest if embed.refusal is None else "",)
            items.append(Item(named, document, chunk, bound, metadata))
        if not items:
            return [], codes
        if document.recorded_at > gate.as_of:
            return [], {R.RETRIEVAL_NOT_YET_RECORDED.value}
        if document.superseded_at is not None and document.superseded_at <= gate.as_of:
            return [], {R.RETRIEVAL_SUPERSEDED.value}
        if purpose not in document.purposes:
            return [], {R.RETRIEVAL_PURPOSE.value}
        if self._differs(document.source):
            return [], {Reason.EVIDENCE_STALE.value}
        return items, codes

    # Ranking ---------------------------------------------------------------

    def _ranked(
        self,
        task: Task,
        query: str,
        scope: _Scope,
        codes: set[str],
        question: Question | None,
    ) -> Ranked:
        exact = self._exact(query, scope, include_titles=question is None)
        if question is not None and identifier(query.strip()) is not None:
            # A standalone bibliographic identifier is a request for a held
            # revision. A title that repeats the identifier is not an alias.
            identities = set(exact)
            scope = replace(
                scope,
                items={
                    place: item for place, item in scope.items.items() if place[:4] in identities
                },
            )
        cacheable = self.embedder is None and self.reranker is None
        key = digest_object(
            "retrieval.ranking.v4",
            {
                "query": query,
                "project": task.project,
                "purpose": task.purpose,
                "audience": scope.gate.audience,
                "as_of": task.as_of,
                "generation": scope.generation,
                "candidates": sorted(scope.items),
                "exact": exact,
                "lexical_plan": None
                if question is None
                else [question.terms, question.alternate_phrases],
            },
        )
        places = sorted(scope.items)
        cached = self.store.get_derived(key, scope.gate) if cacheable else None
        if cached is not None:
            return [(places[position], tuple(methods)) for position, methods in cached]

        failures: set[str] = set()
        ranked = self._rank(query, scope, exact, failures, question)
        codes |= failures
        # A model is consulted on every model-backed query, so a warm
        # ranking cannot mask an outage or changed model thresholds.
        if cacheable and places and not any(self.store.withdrawn(place[3]) for place in places):
            positions = {place: i for i, place in enumerate(places)}
            try:
                self.store.put_derived(
                    key,
                    "retrieval.ranking",
                    [[positions[place], list(methods)] for place, methods in ranked],
                    {item.source.digest for item in scope.items.values()},
                    task.policy_revision,
                )
            except OcError as error:
                if error.code != Reason.UNKNOWN_SOURCE:
                    raise
                # A concurrent withdrawal can purge a cache parent before we write.
                raise OcError(
                    Reason.EVIDENCE_STALE, "the permitted sources changed; ask again"
                ) from None
        return ranked

    def _rank(
        self,
        query: str,
        scope: _Scope,
        exact: list[tuple[str, str, str, str]],
        failures: set[str],
        question: Question | None,
    ) -> Ranked:
        items = scope.items
        terms = tokens(query) if question is None else list(question.terms)
        phrases = () if question is None else question.alternate_phrases
        alternatives = sorted({word for phrase in phrases for word in phrase})
        found = self.store.matching({item.chunk for item in items.values()}, terms + alternatives)
        matching = {
            place: self.store.text(item.chunk)
            for place, item in items.items()
            if item.chunk in found
        }
        lengths = {place: item.chunk.tokens for place, item in items.items()}
        lexical = bm25(terms, matching, lengths)
        expanded = bm25(
            alternatives,
            {
                place: text
                for place, text in matching.items()
                if phrases and any(phrase_in(phrase, tokens(text)) for phrase in phrases)
            },
            lengths,
        )
        phrases_ranked = []
        if question is not None and len(question.clauses) == 1 and 2 <= len(terms) <= 8:
            phrase = tuple(terms)
            phrases_ranked = [
                place for place in lexical if phrase_in(phrase, tokens(matching[place]))
            ]
        vector = self._vector(query, scope, failures)
        fused = fuse([lexical, expanded, phrases_ranked, vector])
        order = self._rerank(query, scope, fused, failures)

        # What was asked for by name comes first, at its best matching lines.
        first: list[Place] = []
        for document in exact:
            lines = [place for place in order if place[:4] == document]
            first.append(lines[0] if lines else min(p for p in items if p[:4] == document))
        by_method = {"exact": set(first), "lexical": set(lexical), "vector": set(vector)}
        if question is not None:
            titles: dict[tuple[str, str, str, str], Place] = {}
            for place, item in sorted(items.items()):
                if item.metadata.title and normalized(query) == normalized(item.metadata.title):
                    titles.setdefault(place[:4], place)
            # A title is a discovery hint. It can supply a candidate missing
            # from the content routes, but does not outrank them.
            by_method["title"] = set(titles.values())
            by_method["phrase"] = set(phrases_ranked)
            by_method["terminology"] = set(expanded)
            by_method["reranked"] = {
                new for old, new in zip(fused, order, strict=True) if old != new
            }
            seen = {place[:4] for place in (*first, *order)}
            order += [place for document, place in titles.items() if document not in seen]
        return [
            (place, tuple(name for name, members in by_method.items() if place in members))
            for place in dict.fromkeys(first + order)
        ]

    def _exact(
        self,
        query: str,
        scope: _Scope,
        *,
        include_titles: bool,
    ) -> list[tuple[str, str, str, str]]:
        """Match exact document identities, without expanding to same-byte copies."""
        named = list(dict.fromkeys([query.strip(), *query.split()]))
        identifiers = [identifier(part) for part in named]
        documents = {place[:4]: item for place, item in sorted(scope.items.items())}
        found = {}
        for place, item in documents.items():
            source = item.source
            names = {
                source.path,
                source.path.rpartition("/")[2],
                source.source_id,
                item.document.source.source_id,
                source.digest,
                source.revision,
            }
            aliases = {
                resolved for name in item.metadata.identifiers if (resolved := identifier(name))
            }
            names.update(item.metadata.identifiers)
            positions = [
                i for i, name in enumerate(named) if name in names or identifiers[i] in aliases
            ]
            if 0 in positions:
                found[place] = (0, 0)
            elif (
                include_titles
                and item.metadata.title
                and normalized(query) == normalized(item.metadata.title)
            ):
                found[place] = (1, 0)
            elif positions:
                found[place] = (2, min(positions))
        return sorted(found, key=lambda place: (found[place], place))

    def _differs(self, source: SourceRef) -> bool:
        index = self.indexes.get(source.repository)
        if index is None:
            return False
        try:
            return (
                index.revision != source.revision
                or source.path not in {file.path for file in index.files()}
                or digest_bytes(index.read(source.path)) != source.digest
            )
        except (OcError, OSError):
            return True

    def _vector(self, query: str, scope: _Scope, failures: set[str]) -> list[Place]:
        model = self.embedder
        if model is None:
            return []
        vectors: dict[Place, Sequence[float]] = {}
        missing: dict[Place, str] = {}
        if model.hosted:
            raise OcError(R.RETRIEVAL_HOSTED_REFUSED, "only local models may see source text")
        for place, item in sorted(scope.items.items()):
            decision = scope.gate.check(item.document.source, item.chunk.locator, Action.EMBED)
            if (
                decision.refusal is not None
                or not item.decisions[-1]
                or not self._model_permitted(scope.gate, item)
            ):
                continue
            if decision.decision_digest != item.decisions[-1]:
                raise OcError(Reason.EVIDENCE_STALE, "embedding permission changed; ask again")
            known = self.store.vector(
                item.chunk, model.model_id, scope.gate.policy_revision, decision.decision_digest
            )
            if known is None:
                missing[place] = decision.decision_digest
            else:
                vectors[place] = known
        if not missing and not vectors:
            return []
        texts = [query, *(self.store.text(scope.items[place].chunk) for place in missing)]
        try:
            made = [tuple(float(part) for part in vector) for vector in model.embed(texts)]
            if len(made) != len(texts) or not _usable([*made, *vectors.values()]):
                raise ValueError
        except Exception:  # noqa: BLE001 - any model failure must leave lexical search working
            failures.add(R.RETRIEVAL_VECTOR_UNAVAILABLE.value)
            return []
        for place, vector in zip(missing, made[1:], strict=True):
            item = scope.items[place]
            decision = scope.gate.check(item.document.source, item.chunk.locator, Action.EMBED)
            if (
                self.store.withdrawn(item.source.digest)
                or decision.refusal is not None
                or decision.decision_digest != missing[place]
            ):
                raise OcError(Reason.EVIDENCE_STALE, "embedding permission changed; ask again")
            self.store.put_vector(
                item.chunk, model.model_id, vector, scope.gate.policy_revision, missing[place]
            )
            vectors[place] = vector
        return cosine(made[0], vectors, model.minimum)

    def _rerank(
        self, query: str, scope: _Scope, order: list[Place], failures: set[str]
    ) -> list[Place]:
        if self.reranker is None or not order:
            return order
        if self.reranker.hosted:
            raise OcError(R.RETRIEVAL_HOSTED_REFUSED, "only local models may see source text")
        slots, head = [], []
        for position, place in enumerate(order[:_RERANKED]):
            item = scope.items[place]
            if self._model_permitted(scope.gate, item):
                slots.append(position)
                head.append(place)
        if not head:
            return order
        texts = [self.store.text(scope.items[place].chunk) for place in head]
        try:
            positions = list(self.reranker.rerank(query, texts))
            if sorted(positions) != list(range(len(head))):
                raise ValueError
        except Exception:  # noqa: BLE001 - keep the order there was
            failures.add(R.RETRIEVAL_RERANK_UNAVAILABLE.value)
            return order
        reordered = order.copy()
        for slot, position in zip(slots, positions, strict=True):
            reordered[slot] = head[position]
        return reordered

    def _model_permitted(self, gate: Gate, item: Item) -> bool:
        return not self.store.withdrawn(item.source.digest) and all(
            gate.check(item.document.source, item.chunk.locator, action).refusal is None
            for action in (Action.RETRIEVE_LOCAL, Action.STORE, Action.INDEX, Action.EMBED)
        )

    @staticmethod
    def _locator(scope: _Scope, pick: Pick) -> Locator:
        return pick.locator or scope.items[pick.place].chunk.locator

    def _related(
        self,
        scope: _Scope,
        seeds: list[Pick],
        hops: int,
        limit: int,
    ) -> tuple[list[Pick], bool]:
        if not hops or not seeds:
            return [], False
        by_document: dict[str, list[Place]] = {}
        for place, item in sorted(scope.items.items()):
            by_document.setdefault(item.document.key, []).append(place)
        visited = {scope.items[pick.place].document.key for pick in seeds}
        frontier = list(enumerate(seeds, start=1))
        added: list[Pick] = []
        incomplete = False
        graph = self.claims.references if isinstance(self.claims, RecordedCounterEvidence) else None
        for _ in range(hops):
            next_hop = []
            for rank, pick in frontier:
                item = scope.items[pick.place]
                candidates = [
                    (link.relation, Pointer(link.target, link.locator))
                    for link in item.metadata.references
                    if link.recorded_at <= scope.gate.as_of
                ]
                if graph is not None:
                    candidates += [
                        ("claim_reference", pointer)
                        for pointer in graph(item.source, scope.gate.as_of)
                    ]
                for relation, pointer in candidates:
                    key = document_key(pointer.source)
                    if key in visited:
                        continue
                    eligible = self._counterpoint(scope, pointer, by_document.get(key, []))
                    if eligible is None:
                        incomplete = True
                        continue
                    if len(added) == limit:
                        return added, True
                    visited.add(key)
                    found = Pick(
                        eligible, "related", ("reference",), pointer.locator, rank, relation
                    )
                    added.append(found)
                    next_hop.append((len(seeds) + len(added), found))
            frontier = next_hop
            if not frontier:
                break
        return added, incomplete

    def _coverage(
        self,
        question: Question,
        scope: _Scope,
        chosen: Sequence[Pick],
        hops: int,
        gaps: bool,
        codes: set[str],
    ) -> dict[str, Any]:
        return {
            "facets": [
                {
                    "facet": facet,
                    "candidate_ranks": [
                        rank
                        for rank, pick in enumerate(chosen, start=1)
                        if facet in scope.items[pick.place].metadata.facets
                    ],
                }
                for facet in question.facets
            ],
            "publications": [
                {
                    "rank": rank,
                    "stage": scope.items[pick.place].metadata.publication_stage or "unknown",
                }
                for rank, pick in enumerate(chosen, start=1)
            ],
            "routes": [
                {"rank": rank, "parent_rank": pick.parent_rank, "relation": pick.relation}
                for rank, pick in enumerate(chosen, start=1)
                if pick.parent_rank is not None
            ],
            "max_hops": hops,
            "reference_gaps": gaps,
            "claim_graph_checked": bool(chosen)
            and isinstance(self.claims, RecordedCounterEvidence),
            "counterevidence_incomplete": R.RETRIEVAL_COUNTEREVIDENCE_INCOMPLETE.value in codes,
        }

    # Evidence against ------------------------------------------------------

    def _counterevidence(
        self,
        task: Task,
        scope: _Scope,
        ranked: Ranked,
        chosen: list[Pick],
        codes: set[str],
    ) -> list[Pick]:
        """Known contradictions of the results, which the limit must not cut off.

        One that this task cannot use is reported by a code that names nothing.
        """
        if self.claims is None:
            return []
        if not chosen:
            return []
        report_for = getattr(self.claims, "counterevidence", None)
        if report_for is None:
            # This interface could not say whether an objection had no source.
            codes.add(R.RETRIEVAL_COUNTEREVIDENCE_INCOMPLETE.value)
            return []
        shown = {(pick.place, self._locator(scope, pick)) for pick in chosen}
        shown_docs = {pick.place[:4] for pick in chosen}
        selected = {scope.items[pick.place].source for pick in chosen}
        candidates = dict.fromkeys([*(place for place, _ in ranked), *sorted(scope.items)])
        by_document: dict[str, list[Place]] = {}
        for place in candidates:
            by_document.setdefault(document_key(scope.items[place].source), []).append(place)
        added: list[Pick] = []
        reports = [report_for(source, task.as_of) for source in sorted(selected, key=document_key)]
        for report in reports:
            if report.incomplete:
                codes.add(R.RETRIEVAL_COUNTEREVIDENCE_INCOMPLETE.value)
            for pointer in report.pointers:
                key = document_key(pointer.source)
                own = by_document.get(key, [])
                eligible = self._counterpoint(scope, pointer, own)
                if eligible is None:
                    codes.add(R.RETRIEVAL_COUNTEREVIDENCE_INCOMPLETE.value)
                else:
                    locator = pointer.locator or scope.items[eligible].chunk.locator
                    if (eligible, locator) not in shown and (
                        pointer.locator is not None or eligible[:4] not in shown_docs
                    ):
                        shown.add((eligible, locator))
                        shown_docs.add(eligible[:4])
                        added.append(
                            Pick(eligible, "counterevidence", ("claims",), pointer.locator)
                        )
        return added

    def _counterpoint(
        self, scope: _Scope, pointer: Pointer, places: Sequence[Place]
    ) -> Place | None:
        own = [scope.items[place] for place in places]
        if not own:
            return None
        locator = pointer.locator
        if locator is None:
            # Older evidence entries had a file but no lines. Do not select
            # an arbitrary unblocked chunk from a partially readable file.
            document = own[0].document
            if self.store.refusal(document, scope.gate) is not None:
                return None
            return places[0]
        if self._span(scope.gate, own, locator) is None:
            return None
        return next(
            (
                item.place
                for item in own
                if item.chunk.locator.start_line
                <= locator.start_line
                <= item.chunk.locator.end_line
            ),
            None,
        )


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
