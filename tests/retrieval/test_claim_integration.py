"""Cross-area checks for locators read from the immutable claim graph."""

from __future__ import annotations

from claims.graphs import Graph
from oc.claims.graph import ClaimLog
from oc.core.canonical import digest_bytes
from oc.core.contracts import Locator
from oc.core.paths import line_span
from oc.retrieval.counterevidence import Counterpoints, Pointer, RecordedCounterEvidence
from oc_testing import Case
from retrieval.libraries import AS_OF, LEASE, Library
from retrieval.test_retrieval import codes, ids


class ClaimIntegration(Case):
    def test_exact_counterpoint_location_and_visibility(self) -> None:
        for sensitivity, audience in (("public", "operator"), ("restricted", "editor")):
            with self.subTest(sensitivity=sensitivity):
                made = Library()
                made.add("baseline", LEASE)
                data = b"An independent observation disagreed.\n"
                made.add("objection", data, sensitivity=sensitivity, audience=audience)
                claim_locator = Locator(1, 1, digest_bytes(line_span(LEASE, 1, 1)))
                objection_locator = Locator(1, 1, digest_bytes(line_span(data, 1, 1)))
                graph = Graph().claim(
                    sources=[
                        {
                            "source": made.sources["baseline"],
                            "basis": "MEASURED",
                            "locator": claim_locator.to_dict(),
                        }
                    ],
                )
                graph.evidence(
                    "observation",
                    source=made.sources["objection"],
                    finding="negative",
                    locator=objection_locator.to_dict(),
                ).link("observation", "contradicts", "one-leader-rate")
                recorded = RecordedCounterEvidence(ClaimLog(graph.document))
                self.assertEqual(
                    recorded.counterevidence(made.ref("baseline"), AS_OF),
                    Counterpoints((Pointer(made.ref("objection"), objection_locator),)),
                )
                search = made.retriever(claims=recorded)
                result = search.find(made.task(), "leader", 1)
                expected = ["baseline", "objection"] if sensitivity == "public" else ["baseline"]
                self.assertEqual(ids(result), expected)
                if sensitivity == "restricted":
                    self.assertIn("RETRIEVAL_COUNTEREVIDENCE_INCOMPLETE", codes(result))
                self.assertEqual(result.to_dict(), search.find(made.task(), "leader", 1).to_dict())
