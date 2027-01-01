"""Bounded title similarity for human review, never automatic identity merging."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict

_NOISE = frozenset({"a", "an", "and", "for", "in", "of", "on", "the", "to", "synthetic", "title"})
_MAX_BUCKET = 128


def title_terms(title: str) -> frozenset[str]:
    normal = unicodedata.normalize("NFKC", title).casefold()
    return frozenset(re.findall(r"[^\W_]+", normal[:512])) - _NOISE


class TitleLookup:
    def __init__(self) -> None:
        self._by_term: dict[str, list[int]] = defaultdict(list)

    def add(self, position: int, terms: frozenset[str]) -> None:
        if len(terms) >= 3:
            for term in terms:
                bucket = self._by_term[term]
                if len(bucket) <= _MAX_BUCKET:
                    bucket.append(position)

    def candidates(self, terms: frozenset[str]) -> set[int]:
        if len(terms) < 3:
            return set()
        return {
            index
            for term in terms
            for bucket in [self._by_term.get(term, [])]
            if len(bucket) <= _MAX_BUCKET
            for index in bucket
        }


def similar(left: frozenset[str], right: frozenset[str]) -> bool:
    # Jaccard >= 4/5, and enough shared material to avoid one-word matches.
    shared = len(left & right)
    return shared >= 3 and 5 * shared >= 4 * len(left | right)
