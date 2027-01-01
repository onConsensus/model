"""Small, deterministic query plans for offline scientific retrieval."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from oc.retrieval.metadata import normalized
from oc.retrieval.store import tokens

FACETS = {
    "mechanisms": {"how", "mechanism", "mechanisms", "protocol", "architecture"},
    "assumptions": {"assumption", "assumptions", "premise", "premises", "preconditions"},
    "methods": {"method", "methods", "methodology", "experiment", "measure", "measured"},
    "results": {"result", "results", "findings", "effect", "outcome", "outcomes"},
    "limitations": {"limitation", "limitations", "failure", "fails", "caveats", "uncertainty"},
}
_STOP = frozenset(
    "a an and are as at be by can did do does for from in is it of on or the to was were what "
    "which while with would should under report tell show about explain".split()
)
_CUES = frozenset().union(*FACETS.values())
_CLAUSE = re.compile(r"[;!?]+|\.(?=\s|$)|\b(?:and|but)\s+(?=(?:what|how|which|under)\b)")
# These are discovery aliases. Context-sensitive meanings are confined to the
# explicit domain or to queries containing an anchor.
_ALIASES: tuple[tuple[tuple[str, ...], str | None, set[str]], ...] = (
    (("byzantine fault tolerance", "bft"), "consensus", {"byzantine", "consensus"}),
    (("replicated state machine", "rsm"), "distributed systems", {"replication", "state"}),
    (("randomized controlled trial", "rct"), "methodology", {"trial", "randomized"}),
    (("clock drift", "oscillator skew"), "distributed systems", {"clock", "oscillator"}),
    (("turnout", "participation"), None, set()),
    (("batching", "grouping", "grouped"), None, set()),
    (("overlap", "intersection"), None, set()),
    (("restart", "recovered"), None, set()),
)


@dataclass(frozen=True, slots=True)
class Clause:
    facets: tuple[str, ...]
    terms: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Question:
    clauses: tuple[Clause, ...]
    terms: tuple[str, ...]
    alternate_phrases: tuple[tuple[str, ...], ...]

    @property
    def facets(self) -> tuple[str, ...]:
        asked = {facet for clause in self.clauses for facet in clause.facets}
        return tuple(facet for facet in FACETS if facet in asked)


def phrase_in(needle: tuple[str, ...], haystack: Sequence[str]) -> bool:
    n = len(needle)
    return any(tuple(haystack[i : i + n]) == needle for i in range(len(haystack) - n + 1))


def plan(query: str, domain: str | None) -> Question:
    clauses = []
    preceding: tuple[str, ...] = ()
    for part in _CLAUSE.split(normalized(query)):
        words = tokens(part)
        if not words:
            continue
        found = set(words)
        facets = tuple(name for name, cues in FACETS.items() if cues & found)
        if "under" in found and "assumptions" not in facets:
            facets += ("assumptions",)
        terms = tuple(dict.fromkeys(word for word in words if word not in _STOP | _CUES))
        if not terms:
            terms = preceding
        else:
            preceding = terms
        clauses.append(Clause(facets or ("mechanisms",), terms))
    words = tokens(query)
    literal = tuple(dict.fromkeys(word for clause in clauses for word in clause.terms))
    expansions = set()
    explicit = normalized(domain) if domain else None
    for group, family, anchors in _ALIASES:
        if family and (
            explicit != family and (explicit is not None or not anchors.intersection(words))
        ):
            continue
        phrases = {tuple(tokens(term)) for term in group}
        matched = {term for term in phrases if phrase_in(term, words)}
        if matched:
            expansions.update(phrases - matched)
    return Question(tuple(clauses), literal or tuple(words), tuple(sorted(expansions)))
