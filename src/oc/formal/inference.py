"""Syntactic entailment rules over typed Boolean terms."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence

from oc.core.canonical import canonical_bytes
from oc.formal.expressions import Term


def _conjuncts(term: Term) -> tuple[Term, ...]:
    return term.args if term.op == "and" else (term,)


def follows(rule: str, inputs: Sequence[Term], output: Term) -> bool:
    if rule == "COPY":
        return len(inputs) == 1 and inputs[0] == output
    if rule == "AND_INTRO":
        return (
            len(inputs) >= 2
            and output.op == "and"
            and Counter(v for term in inputs for v in _conjuncts(term)) == Counter(output.args)
        )
    if rule == "AND_ELIM":
        return len(inputs) == 1 and inputs[0].op == "and" and output in inputs[0].args
    if rule == "MODUS_PONENS" and len(inputs) == 2:
        return any(
            implication.op == "implies" and implication.args == (given, output)
            for given, implication in (inputs, tuple(reversed(inputs)))
        )
    return False


def incompatible(terms: Iterable[tuple[str, Term]]) -> set[str]:
    contradictions: set[str] = set()
    positive: dict[bytes, set[str]] = {}
    negative: dict[bytes, set[str]] = {}
    for name, term in terms:
        for piece in _conjuncts(term):
            if piece.op == "boolean" and piece.detail is False:
                contradictions.add(name)
            if piece.op == "not":
                key = canonical_bytes(piece.args[0].canonical())
                negative.setdefault(key, set()).add(name)
            else:
                key = canonical_bytes(piece.canonical())
                positive.setdefault(key, set()).add(name)
    return contradictions | {
        name for key in positive.keys() & negative.keys() for name in positive[key] | negative[key]
    }
