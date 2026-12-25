"""Rank works for a question, then look for what speaks against them.

The order is identifiers, terms, then rare title words and optional semantic
candidates. The search for opposing notes, limitations and notices runs apart
from the ranking, over everything the audience may use. A low rank therefore
never hides a contradiction.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from oc.bibliography.library import Version, fold
from oc.bibliography.notes import Note
from oc.core.canonical import digest_object, load_file
from oc.core.contracts import Task
from oc.core.errors import OcError
from oc.core.interfaces import Retriever
from oc.core.schema import validate
from oc.literature.corpus import AGAINST, Corpus, Stance, View
from oc.literature.question import Question, Term, read_question
from oc.literature.reasons import LiteratureReason as R

MODES = ("exact", "hybrid", "reranked")
# Whole numbers, so every machine computes the same order.
_WEIGHTS = {"mechanism": 80, "assumption": 40, "outcome": 40, "population": 20, "concept": 30}
_IDENTIFIER, _WORD, _SEMANTIC, _DIFFERS = 1000, 12, 30, -30


@dataclass(slots=True)
class Candidate:
    """One work with the reasons for its place."""

    work: str
    versions: list[Version]
    notes: list[Note]
    reasons: dict[str, int] = field(default_factory=dict)
    differs: tuple[str, ...] = ()

    @property
    def score(self) -> int:
        return sum(self.reasons.values())

    @property
    def covered(self) -> int:
        return sum(1 for reason in self.reasons if reason.startswith("term "))


class Reranker(Protocol):
    """Returns the same works in another order. It can neither add nor drop one."""

    name: str

    def order(self, question: Question, candidates: Sequence[Candidate]) -> Sequence[str]: ...


class CoverageReranker:
    """Prefers works that answer more parts of the question."""

    name = "coverage"

    def order(self, question: Question, candidates: Sequence[Candidate]) -> Sequence[str]:
        ranked = sorted(candidates, key=lambda c: (-c.covered, len(c.differs), -c.score, c.work))
        return [c.work for c in ranked]


class RecordedReranker:
    """An order that a model produced earlier, for exactly this question and corpus."""

    name = "recorded"

    def __init__(self, document: Any, corpus_digest: str) -> None:
        validate(document, "v1/literature/orders.schema.json")
        if document["corpus_digest"] != corpus_digest:
            raise OcError(R.LITERATURE_ORDER_INVALID, "the order was made for another corpus")
        self._orders = {item["question"]: item["works"] for item in document["orders"]}

    @classmethod
    def load(cls, path: Path, corpus_digest: str) -> RecordedReranker:
        return cls(load_file(path), corpus_digest)

    def order(self, question: Question, candidates: Sequence[Candidate]) -> Sequence[str]:
        if question.text not in self._orders:
            raise OcError(R.LITERATURE_ORDER_INVALID, "no order is recorded for this question")
        return list(self._orders[question.text])


def _title(version: Version) -> str:
    return next((str(value) for value, _, _ in version.stated("title")), "")


def _published(version: Version) -> str:
    return min((str(value) for value, _, _ in version.stated("date")), default="")


class Search:
    def __init__(
        self, corpus: Corpus, *, audience: str = "editor", hosted: bool = False,
        retriever: Retriever | None = None, task: Task | None = None,
        reranker: Reranker | None = None,
    ) -> None:  # fmt: skip
        self.corpus = corpus
        self.view: View = corpus.view(audience, hosted=hosted)
        self.hosted = hosted
        self._retriever, self._task = retriever, task
        self._reranker = reranker or CoverageReranker()
        self._by_id = {note.note_id: note for note in self.view.notes}
        self._works = {v.key: v.work for v in self.view.versions}

    # Ranking.

    def _candidates(self, question: Question, mode: str, codes: set[str]) -> list[Candidate]:
        works: dict[str, Candidate] = {}
        for version in self.view.versions:
            works.setdefault(version.work, Candidate(version.work, [], [])).versions.append(version)
        for note in self.view.notes:
            works[self._works[note.version]].notes.append(note)
        if question.published_by:
            limit = question.published_by
            for work in list(works.values()):
                dates = {v.key: _published(v) for v in work.versions}
                if not all(dates.values()):
                    codes.add(R.LITERATURE_DATE_UNKNOWN.value)
                work.versions = [
                    v for v in work.versions if dates[v.key] and dates[v.key][: len(limit)] <= limit
                ]
                kept = {v.key for v in work.versions}
                work.notes = [n for n in work.notes if n.version in kept]
                if not work.versions:
                    del works[work.work]
        titles = {
            w.work: set().union(*(fold(_title(v)).split() for v in w.versions))
            for w in works.values()
        }
        frequency = Counter(word for words in titles.values() for word in words)
        semantic = self._semantic(question, codes) if mode != "exact" else {}
        for work in works.values():
            for identifier in question.identifiers:
                if any(v in work.versions for v in self.corpus.library.find(identifier)):
                    work.reasons[f"identifier {identifier}"] = _IDENTIFIER
            stated: set[Term] = set()
            for version in work.versions:
                stated |= set(self.corpus.lexicon.read(_title(version))[0])
            in_title = frozenset(stated)
            for note in work.notes:
                stated |= set(self.corpus.terms[note.note_id])
            work.differs = self.corpus.lexicon.differs(question.terms, stated - set(question.terms))
            for term in question.terms:
                # Exact mode uses only what the title itself names.
                if term in (in_title if mode == "exact" else stated):
                    work.reasons[f"term {term.term}"] = _WEIGHTS[term.facet]
            if mode == "exact":
                continue
            for word in question.unread:
                if word in titles[work.work] and frequency[word] * 2 <= max(len(works), 2):
                    work.reasons[f"title word {word}"] = _WORD
            if work.work in semantic:
                work.reasons["semantic candidate"] = max(_SEMANTIC - semantic[work.work], 1)
            if work.reasons and work.differs:
                work.reasons["assumption differs"] = _DIFFERS
        found = [w for w in works.values() if any(v > 0 for v in w.reasons.values())]
        return sorted(found, key=lambda c: (-c.score, c.work))

    def _semantic(self, question: Question, codes: set[str]) -> dict[str, int]:
        if self._retriever is None or self._task is None:
            return {}
        result = self._retriever.retrieve(self._task, question.text, 20)
        codes.update(result.exclusion_codes)
        held = {h.source: self._works[h.version] for h in self.corpus.library.holdings.values()}
        ranks: dict[str, int] = {}
        for hit in result.hits:
            if hit.source in held:
                ranks.setdefault(held[hit.source], hit.rank)
            else:
                codes.add(R.LITERATURE_CANDIDATE_UNMAPPED.value)
        return ranks

    def _reranked(self, question: Question, found: list[Candidate]) -> list[Candidate]:
        """Works named by identifier stay first; the model may only order the rest."""
        named = [c for c in found if any(r.startswith("identifier") for r in c.reasons)]
        rest = {c.work: c for c in found if c not in named}
        order = list(self._reranker.order(question, list(rest.values())))
        if sorted(order) != sorted(rest):
            raise OcError(R.LITERATURE_ORDER_INVALID, "a reranker added, dropped or repeated works")
        return named + [rest[work] for work in order]

    # Everything that speaks against the results.

    def _against(self, shown: set[str], question: Question) -> list[dict[str, Any]]:
        """Disagreements that involve a shown work on either side, or the question itself."""
        wanted = {t for t in question.terms if t.facet in ("mechanism", "outcome")}
        found = []
        for stance in self.view.stances:
            if stance.stance not in AGAINST:
                continue
            note, target = self._by_id[stance.note_id], self._by_id[stance.target]
            about = set(self.corpus.terms[note.note_id]) | set(self.corpus.terms[target.note_id])
            sides = {self._works[target.version], self._works[note.version]}
            if sides & shown or (wanted and wanted <= about):
                found.append({
                    "stance": stance.stance, "proposed": stance.origin == "machine",
                    "note": self._note(note), "target": self._note(target),
                    "ranked": self._works[note.version] in shown,
                })  # fmt: skip
        return sorted(found, key=lambda f: (f["target"]["note_id"], f["note"]["note_id"]))

    # Output.

    def _note(self, note: Note) -> dict[str, Any]:
        return {
            "note_id": note.note_id, "version": note.version, "kind": note.kind,
            "text": note.text, "interpretation": note.interpretation, "origin": note.origin,
            "places": [p.to_dict() for p in note.places], "digest": note.digest,
        }  # fmt: skip

    def _replication(self, notes: Sequence[Note]) -> str:
        mine = {n.note_id for n in notes if n.kind == "result"}
        checks = [s for s in self.view.stances if s.target in mine
                  and s.stance in ("replicates", "does_not_replicate")
                  and self._works[self._by_id[s.note_id].version]
                  != self._works[self._by_id[s.target].version]]  # fmt: skip
        settled = {s.stance for s in checks if s.origin == "human"}
        if len(settled) == 2:
            return "mixed"
        if settled:
            return "replicated" if settled == {"replicates"} else "not_replicated"
        return "proposed" if checks else "not_recorded"

    def _row(self, rank: int, item: Candidate) -> dict[str, Any]:
        library, held = self.corpus.library, self.corpus.library.holdings
        parts: Mapping[str, list[Note]] = defaultdict(list)
        for note in item.notes:
            parts["interpretation" if note.interpretation else note.kind].append(note)
        mine = {n.note_id for n in item.notes}

        def about(*names: str) -> list[dict[str, Any]]:
            chosen: list[Stance] = [
                s for s in self.view.stances if s.target in mine and s.stance in names
            ]
            return [{"stance": s.stance, "proposed": s.origin == "machine",
                     "note": self._note(self._by_id[s.note_id])} for s in chosen]  # fmt: skip

        gaps: set[str] = set()
        replication = self._replication(item.notes)
        if not any(v.key in held for v in item.versions):
            gaps.add(R.LITERATURE_COPY_UNAVAILABLE)
        if not parts["result"]:
            gaps.add(R.LITERATURE_NOT_READ)
        elif not parts["limitation"]:
            gaps.add(R.LITERATURE_NO_LIMITATION)
        if replication in ("not_recorded", "proposed"):
            gaps.add(R.LITERATURE_NO_REPLICATION)
        if not any(o.record.peer_review for v in item.versions for o in v.seen):
            gaps.add(R.LITERATURE_REVIEW_UNKNOWN)
        if item.differs:
            gaps.add(R.LITERATURE_ASSUMPTION_DIFFERS)
        notices = [{"version": v.key, "relation": r, "by": by}
                   for v in item.versions for r, by, _ in v.notices]  # fmt: skip
        read = {n.version for n in item.notes}
        if any(n["relation"] == "replaced_by" and n["version"] in read for n in notices):
            gaps.add(R.LITERATURE_NEWER_VERSION)
        if any(n["relation"] not in ("replaced_by",) for n in notices):
            gaps.add(R.LITERATURE_NOTICE)
        return {
            "rank": rank, "work": item.work, "relevance": dict(sorted(item.reasons.items())),
            "assumptions_that_differ": list(item.differs),
            "versions": [
                {"version": v.key, "kind": v.kinds[0] if len(v.kinds) == 1 else "conflict",
                 "title": None if self.hosted else _title(v) or None,
                 "held": v.key in held, "read": v.key in read,
                 "questions": sorted({q.code for q in library.review if q.subject == v.key})}
                for v in sorted(item.versions, key=lambda v: (v.identity.order, v.content))
            ],
            **{name: [self._note(n) for n in parts[name]]
               for name in ("method", "assumption", "scope", "result", "limitation", "artifact",
                            "interpretation")},
            "replication": replication,
            "supporting": about("supports", "replicates"),
            "opposing": about(*AGAINST),
            "notices": notices, "gaps": sorted(gaps),
        }  # fmt: skip

    def run(self, text: str, *, mode: str = "hybrid", limit: int = 5) -> dict[str, Any]:
        """A `v1/literature/matrix` document. Nothing in it is a quotation."""
        question = read_question(text, self.corpus.lexicon)
        codes = set(self.view.withheld)
        found = self._candidates(question, mode, codes)
        if mode == "reranked":
            found = self._reranked(question, found)
        rows = [self._row(rank, item) for rank, item in enumerate(found[:limit], 1)]
        shown = {row["work"] for row in rows}
        met = {t for c in found[:limit] for t in question.terms if f"term {t.term}" in c.reasons}
        if self.view.withheld:
            codes.add(R.LITERATURE_OPPOSING_INCOMPLETE.value)
        if not rows:
            codes.add(R.LITERATURE_NOTHING_FOUND.value)
        if not question.terms and not question.identifiers:
            codes.add(R.LITERATURE_QUESTION_UNREAD.value)
        result = {
            "schema_version": "1.0", "as_of": self.corpus.library.as_of, "mode": mode,
            "reranker": self._reranker.name if mode == "reranked" else None,
            "corpus_digest": self.corpus.digest, "policy_revision": self.corpus.policy_revision,
            "question": question.to_dict(), "rows": rows, "not_shown": len(found) - len(rows),
            "against": self._against(shown, question),
            "uncovered": [t.term for t in question.terms if t not in met]
            + [str(i) for i in question.identifiers if not self.corpus.library.find(i)],
            "codes": sorted(codes),
        }  # fmt: skip
        validate(result, "v1/literature/matrix.schema.json")
        return result


def matrix_digest(result: Mapping[str, Any]) -> str:
    return digest_object("literature.matrix", dict(result))
