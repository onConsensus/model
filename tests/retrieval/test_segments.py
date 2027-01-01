"""Preserve scientific blocks, their exact citations, and admission controls."""

from __future__ import annotations

from unittest.mock import Mock

from oc.core.canonical import digest_bytes
from oc.core.contracts import Locator
from oc.core.paths import line_span
from oc.retrieval.reasons import RetrievalReason as R
from oc.retrieval.segments import scientific_segments
from oc.retrieval.store import Store
from oc_testing import Case
from retrieval.libraries import AS_OF, T0, Library

SAMPLE = (
    b"---\ntitle: Synthetic block retrieval\n---\n# Findings\n\n"
    b"The invented estimate follows.\n\n"
    b"$$\nphaseweight=4\n$$\n\n"
    b"| Case | Count |\n| :-- | --: |\n| synthetic | 4 |\n\n"
    b"```text\n# inside code\n```\n\n"
    b"See the synthetic evidence [1].\n"
)


class Segments(Case):
    def test_exact_blocks_and_line_spanning_citation(self) -> None:
        segments = list(scientific_segments(SAMPLE))
        for location, text in segments:
            exact = line_span(SAMPLE, location.start_line, location.end_line)
            self.assertEqual((location.span_digest, text.encode()), (digest_bytes(exact), exact))
        by_start = {location.start_line: location.end_line for location, _ in segments}
        for start, end in ((1, 3), (4, 4), (8, 10), (12, 14), (16, 18)):
            self.assertEqual(by_start[start], end)
        self.assertEqual(
            [line for first, last in by_start.items() for line in range(first, last + 1)],
            list(range(1, 21)),
        )

        made = Library(Store(structured_segments=True))
        made.add("synthetic-study", SAMPLE)
        search = made.retriever()
        source = made.ref("synthetic-study")
        excerpt = line_span(SAMPLE, 5, 14)
        combined = Locator(5, 14, digest_bytes(excerpt))
        self.assertEqual(search.read_locator(made.task(), source, combined), excerpt)
        found = search.find(made.task(), "phaseweight", 1)
        self.assertEqual(found.result.hits[0].locator.start_line, 8)
        self.assertEqual(found.result.hits[0].locator.end_line, 10)
        before = search.context(found, 1000)
        self.assertEqual(before, search.context(search.find(made.task(), "phaseweight", 1), 1000))
        made.store.withdraw(source.digest, "SYNTHETIC_TEST", AS_OF)
        self.assertReason("EVIDENCE_MISSING", search.read_locator, made.task(), source, combined)

    def test_unclosed_or_oversized_blocks_do_not_partly_admit(self) -> None:
        for broken in (b"\n```text\nunterminated\n", b"\n$$\n" + b"x" * 65000 * 2 + b"\n$$"):
            with self.subTest(length=len(broken)):
                made = Library(Store(structured_segments=True))
                self.assertReason(R.RETRIEVAL_SEGMENTATION_INCOMPLETE, made.add, "bad", broken)
                self.assertIsNone(made.store.document(made.ref("bad")))

    def test_gate_refuses_acquisition_before_opening_the_source(self) -> None:
        made = Library(Store(structured_segments=True))
        made.add("synthetic-study", SAMPLE, admit=False)
        made.document["instruments"][0]["permits"]["acquire"] = "DENY"
        read = Mock(return_value=SAMPLE)
        codes = made.store.admit(
            made.ref("synthetic-study"),
            read,
            made.gate(),
            recorded_at=T0,
            purposes=["research_answer"],
        )
        self.assertTrue(codes)
        read.assert_not_called()

    def test_cannot_reinterpret_an_existing_index_as_structured(self) -> None:
        self.assertReason(
            R.RETRIEVAL_STORE_UNSAFE,
            Store,
            self.tempdir(),
            structured_segments=True,
        )
