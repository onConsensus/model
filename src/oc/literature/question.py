"""Read a question into the parts a literature search needs.

A lexicon that a person maintains names each term and its aliases. The longest
name wins, so "Tidewheel-F" is never read as "Tidewheel". Words that no term
explains are reported, not guessed at.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from oc.bibliography.identifiers import Identifier, parse
from oc.bibliography.library import fold
from oc.core.contracts import check_version
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.engineering.yamlish import parse as parse_yaml
from oc.engineering.yamlish import strings
from oc.literature.reasons import LiteratureReason as R

FACETS = ("mechanism", "population", "assumption", "outcome", "concept")
_IGNORED = frozenset(
    "a an and any are as at be been by can compare compared could do does evidence for from "
    "had has have how if in into is it its literature may more most much no not of on or paper "
    "papers published report reported reports say says should show shows studies study "
    "than that the their there these this those to under us use used versus vs was were what when where whether "
    "which who why will with without work works would".split()
)
_PUBLISHED_BY = re.compile(r"\b(?:as of|until|up to|before the end of)\s+(\d{4}(?:-\d{2}){0,2})\b")


@dataclass(frozen=True, slots=True, order=True)
class Term:
    facet: str
    term: str


class Lexicon:
    """`excludes` names assumptions that cannot hold together with a term."""

    def __init__(self, document: Any) -> None:
        check_version(document)
        validate(document, "v1/literature/lexicon.schema.json")
        self._names: dict[tuple[str, ...], Term] = {}
        self.excludes: dict[str, frozenset[str]] = {}
        facets: dict[str, Term] = {}
        for item in document["terms"]:
            term = Term(item["facet"], item["term"])
            if term.term in facets:
                raise OcError(R.LITERATURE_LEXICON_INVALID, "a term is repeated", where=term.term)
            facets[term.term] = term
            self.excludes[term.term] = frozenset(item["excludes"])
            for name in item["names"]:
                words = tuple(fold(name).split())
                if not words or self._names.setdefault(words, term) != term:
                    raise OcError(
                        R.LITERATURE_LEXICON_INVALID, "a name is empty or names two terms",
                        where=term.term,
                    )  # fmt: skip
        if set().union(*self.excludes.values(), frozenset()) - set(facets):
            raise OcError(R.LITERATURE_LEXICON_INVALID, "an excluded term does not exist")
        self._longest = max(map(len, self._names), default=0)

    def read(self, text: str) -> tuple[tuple[Term, ...], tuple[str, ...]]:
        """The terms in a text, and the words that belong to none."""
        words, at = fold(text).split(), 0
        terms: dict[Term, None] = {}
        left: list[str] = []
        while at < len(words):
            for size in range(min(self._longest, len(words) - at), 0, -1):
                if term := self._names.get(tuple(words[at : at + size])):
                    terms[term] = None
                    at += size
                    break
            else:
                left.append(words[at])
                at += 1
        return tuple(terms), tuple(left)

    def differs(self, wanted: Iterable[Term], stated: Iterable[Term]) -> tuple[str, ...]:
        """Stated terms that contradict a wanted one."""
        wanted, stated = tuple(wanted), tuple(stated)
        return tuple(sorted({
            s.term for s in stated for w in wanted
            if s.term in self.excludes[w.term] or w.term in self.excludes[s.term]
        }))  # fmt: skip


def glossary_terms(text: str, taken: Iterable[str] = ()) -> list[dict[str, Any]]:
    """The publication's glossary as terms. Its entries name no facet, so all are concepts."""
    known = {fold(name) for name in taken}
    result = []
    for slug, entry in parse_yaml(text).mapping().items():
        display = entry.get("display")
        names = [(display.text() if display else None) or slug, *strings(entry.get("aliases"))]
        names = [n for n in names if fold(n) not in known]
        known |= {fold(n) for n in names}
        if names:
            result.append({"facet": "concept", "term": slug, "names": names, "excludes": []})
    return result


@dataclass(frozen=True, slots=True)
class Question:
    text: str
    identifiers: tuple[Identifier, ...]
    terms: tuple[Term, ...]
    published_by: str | None
    unread: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "identifiers": [str(i) for i in self.identifiers],
            "facets": {f: [t.term for t in self.terms if t.facet == f] for f in FACETS},
            "published_by": self.published_by,
            "unread": list(self.unread),
        }


def read_question(text: str, lexicon: Lexicon) -> Question:
    """Refuses a question that holds nothing to search for."""
    rest, found = [], []
    for word in re.sub(r"\b(RFC|EIP|ERC|BIP|FIPS)\s+(?=\d)", r"\1-", text).split():
        try:
            found.append(parse(word.strip("()[],;?!\"'")))
        except OcError:
            rest.append(word)
    body = " ".join(rest)
    date = _PUBLISHED_BY.search(body)
    terms, left = lexicon.read(_PUBLISHED_BY.sub(" ", body))
    unread = tuple(dict.fromkeys(w for w in left if w not in _IGNORED))
    if not found and not terms and not unread:
        raise OcError(R.LITERATURE_QUESTION_UNREAD, "the question names nothing to search for")
    return Question(text, tuple(dict.fromkeys(found)), terms, date[1] if date else None, unread)
