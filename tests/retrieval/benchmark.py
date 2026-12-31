"""Offline development benchmark. Run with PYTHONPATH=tests:src python -m retrieval.benchmark."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from time import perf_counter_ns
from typing import Any

import oc_testing
from oc.core.canonical import digest_bytes, load_file, pretty
from oc.core.paths import line_span
from oc.retrieval.metadata import Metadata
from oc.retrieval.store import tokens
from retrieval.libraries import Library

CASES = oc_testing.FIXTURES / "retrieval/development/cases.json"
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


def measure(path: Path = CASES, *, timing: bool = False) -> dict[str, Any]:
    cases = load_file(path)
    made = Library()
    try:
        for record in cases["documents"]:
            made.add(
                record["id"],
                record["text"].encode(),
                metadata=Metadata(title=record["title"], identifiers=(record["identifier"],)),
            )
        task = made.task()
        modes: dict[str, Any] = {}
        for mode, model in (("lexical", None), ("hybrid", DevelopmentEmbedder())):
            retriever = made.retriever(embedder=model)
            relevant = returned = correct = valid = expected = 0
            samples = []
            for case in cases["queries"]:
                wanted = set(case["expected"])
                start = perf_counter_ns()
                hits = retriever.find(task, case["query"], 5).result.hits
                samples.append(perf_counter_ns() - start)
                observed = {hit.source.source_id for hit in hits}
                expected += len(wanted)
                relevant += len(wanted & observed)
                returned += len(hits)
                correct += observed == wanted
                for hit in hits:
                    data = made.data[hit.source.source_id]
                    valid += (
                        hit.source == made.ref(hit.source.source_id)
                        and hit.locator.start_line == hit.locator.end_line == 1
                        and hit.locator.span_digest == digest_bytes(line_span(data, 1, 1))
                    )
            modes[mode] = {
                "recall_at_5": [relevant, expected],
                "citation_precision": [valid, returned],
                "relevance_precision": [relevant, returned],
                "exact_result_sets": [correct, len(cases["queries"])],
            }
            if timing:
                samples.sort()
                middle = len(samples) // 2
                modes[mode]["median_query_us"] = (samples[middle] + samples[~middle]) // 2000
        return {"fixtures": digest_bytes(path.read_bytes()), "modes": modes}
    finally:
        made.store.close()


if __name__ == "__main__":
    print(pretty(measure(timing=True)))
