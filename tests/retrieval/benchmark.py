"""Offline development benchmark. Run with PYTHONPATH=tests:src python -m retrieval.benchmark."""

from __future__ import annotations

from collections.abc import Sequence
from fractions import Fraction
from math import log2
from pathlib import Path
from time import perf_counter_ns
from typing import Any

import oc_testing
from oc.core.canonical import digest_bytes, load_file, pretty
from oc.core.paths import line_span
from oc.retrieval.metadata import Filters, Metadata
from oc.retrieval.question import phrase_in
from oc.retrieval.store import Store, tokens
from retrieval.libraries import Library

CASES = oc_testing.FIXTURES / "retrieval/development/cases.json"
SCIENTIFIC = CASES.with_name("scientific.json")
CONCEPTS = (
    {"drift", "skew"},
    {"grouped", "grouping", "batching"},
    {"intersection", "overlap"},
    {"recovered", "restart"},
    {"turnout", "participation"},
)


class DevelopmentEmbedder:
    model_id = "synthetic-concepts-v1"
    hosted = False
    minimum = 0.9

    def embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        result = []
        for text in texts:
            words = set(tokens(text))
            result.append([float(bool(words & concept)) for concept in CONCEPTS])
        return result


class DevelopmentReranker:
    model_id = "synthetic-phrase-order-v1"
    hosted = False

    def rerank(self, query: str, texts: Sequence[str]) -> Sequence[int]:
        terms = tuple(tokens(query))
        words = [tokens(text) for text in texts]
        return sorted(
            range(len(texts)),
            key=lambda index: (
                -int(phrase_in(terms, words[index])),
                -len(set(terms).intersection(words[index])),
                index,
            ),
        )


def _dcg(grades: Sequence[int]) -> float:
    return sum((2**grade - 1) / log2(rank + 1) for rank, grade in enumerate(grades, start=1))


def measure(
    path: Path = CASES,
    *,
    timing: bool = False,
    scientific: bool = False,
    structured_segments: bool = False,
) -> dict[str, Any]:
    cases = load_file(path)
    made = Library(Store(structured_segments=structured_segments))
    try:
        for record in cases["documents"]:
            made.add(
                record["id"],
                record["text"].encode(),
                metadata=Metadata(
                    title=record["title"],
                    identifiers=(record["identifier"],),
                    domains=tuple(record.get("domains", ())),
                ),
                sensitivity=record.get("sensitivity", "public"),
                audience="editor" if record.get("sensitivity") == "restricted" else "operator",
            )
        task = made.task()
        modes: dict[str, Any] = {}
        for mode, model, reranker in (
            ("lexical", None, None),
            ("hybrid", DevelopmentEmbedder(), None),
            ("reranked", DevelopmentEmbedder(), DevelopmentReranker()),
        ):
            retriever = made.retriever(embedder=model, reranker=reranker)
            relevant = returned = correct = valid = expected = 0
            support = assessed = positive = 0
            reciprocal = Fraction()
            ndcg = 0.0
            samples = []
            for case in cases["queries"]:
                wanted = set(case["expected"])
                start = perf_counter_ns()
                hits = retriever.find(
                    task,
                    case["query"],
                    5,
                    filters=Filters(domain=case.get("domain")),
                    scientific=scientific,
                ).result.hits
                samples.append(perf_counter_ns() - start)
                observed = {hit.source.source_id for hit in hits}
                expected += len(wanted)
                relevant += len(wanted & observed)
                returned += len(hits)
                correct += observed == wanted
                grades = case.get("grades", dict.fromkeys(wanted, 1))
                if grades:
                    positive += 1
                    first = next(
                        (i for i, hit in enumerate(hits, 1) if hit.source.source_id in wanted), None
                    )
                    reciprocal += Fraction(1, first) if first is not None else 0
                    seen = set()
                    ranked_grades = []
                    for hit in hits:
                        name = hit.source.source_id
                        ranked_grades.append(grades.get(name, 0) if name not in seen else 0)
                        seen.add(name)
                    ndcg += _dcg(ranked_grades) / _dcg(sorted(grades.values(), reverse=True)[:5])
                for hit in hits:
                    name = hit.source.source_id
                    data = made.data[name]
                    span = line_span(data, hit.locator.start_line, hit.locator.end_line)
                    verified = hit.source == made.ref(
                        name
                    ) and hit.locator.span_digest == digest_bytes(span)
                    valid += verified
                    if "support" in case:
                        assessed += 1
                        quote = case["support"].get(name)
                        support += bool(verified and quote is not None and quote.encode() in span)
            modes[mode] = {
                "recall_at_5": [relevant, expected],
                "citation_precision": [valid, returned],
                "relevance_precision": [relevant, returned],
                "exact_result_sets": [correct, len(cases["queries"])],
                "mrr_at_5_ppm": round(1_000_000 * reciprocal / positive) if positive else None,
                "ndcg_at_5_ppm": round(1_000_000 * ndcg / positive) if positive else None,
                "ranking_denominator": positive,
                "labeled_citation_support": [support, assessed],
            }
            if timing:
                samples.sort()
                middle = len(samples) // 2
                modes[mode]["median_query_us"] = (samples[middle] + samples[~middle]) // 2000
        return {"fixtures": digest_bytes(path.read_bytes()), "modes": modes}
    finally:
        made.store.close()


if __name__ == "__main__":
    print(
        pretty(
            {
                "historical": measure(timing=True),
                "plain_same_cases": measure(SCIENTIFIC, timing=True),
                "scientific": measure(SCIENTIFIC, timing=True, scientific=True),
                "structured_same_cases": measure(
                    SCIENTIFIC,
                    timing=True,
                    scientific=True,
                    structured_segments=True,
                ),
            }
        )
    )
