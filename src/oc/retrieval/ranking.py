"""Ordering. Every function here sees permitted text only.

Word statistics come from the permitted chunks and not from the whole index.
Otherwise the scores would reveal what a blocked record contains.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence
from fractions import Fraction
from typing import Protocol

from oc.retrieval.store import tokens

_K1, _B = 1.2, 0.75
_FUSION = 60


class Embedder(Protocol):
    """An optional local model. `hosted` ones are refused.

    `minimum` is the least cosine similarity its owner accepts as a match.
    """

    model_id: str
    hosted: bool
    minimum: float

    def embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]: ...


class Reranker(Protocol):
    """An optional local model. Returns the positions of `texts`, best first."""

    model_id: str
    hosted: bool

    def rerank(self, query: str, texts: Sequence[str]) -> Sequence[int]: ...


def bm25[Key: tuple[object, ...]](
    terms: Sequence[str], matching: Mapping[Key, str], permitted: Mapping[Key, int]
) -> list[Key]:
    """Best first. `permitted` gives the length of every permitted chunk."""
    counts = {key: Counter(tokens(text)) for key, text in matching.items()}
    average = sum(permitted.values()) / max(len(permitted), 1) or 1.0
    scores: dict[Key, float] = {}
    for term in sorted(set(terms)):
        holding = [key for key, count in counts.items() if count[term]]
        weight = math.log(1 + (len(permitted) - len(holding) + 0.5) / (len(holding) + 0.5))
        for key in holding:
            count = counts[key][term]
            length = _K1 * (1 - _B + _B * permitted[key] / average)
            scores[key] = scores.get(key, 0.0) + weight * count * (_K1 + 1) / (count + length)
    return _best(scores)


def cosine[Key: tuple[object, ...]](
    query: Sequence[float], vectors: Mapping[Key, Sequence[float]], minimum: float
) -> list[Key]:
    scores = {}
    for key, vector in vectors.items():
        size = math.hypot(*query) * math.hypot(*vector)
        score = math.sumprod(query, vector) / size if size else 0.0
        if score >= minimum:
            scores[key] = score
    return _best(scores)


def _best[Key: tuple[object, ...]](scores: Mapping[Key, float]) -> list[Key]:
    """Rounded, so that the last bit of a float never decides. Ties go by key."""
    return sorted(scores, key=lambda key: (-round(scores[key], 9), key))


def fuse[Key: tuple[object, ...]](rankings: Sequence[Sequence[Key]]) -> list[Key]:
    """Reciprocal rank fusion, with exact arithmetic."""
    scores: dict[Key, Fraction] = {}
    for ranking in rankings:
        for position, key in enumerate(ranking, start=1):
            scores[key] = scores.get(key, Fraction(0)) + Fraction(1, _FUSION + position)
    return sorted(scores, key=lambda key: (-scores[key], key))
