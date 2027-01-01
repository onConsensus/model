"""Synthetic discovery, context, and revocation tests."""

from __future__ import annotations

from unittest.mock import patch

from claims.graphs import T1, Graph
from oc.claims.graph import ClaimLog
from oc.core.canonical import digest_bytes, pretty
from oc.core.contracts import Locator
from oc.core.paths import line_span
from oc.core.schema import validate
from oc.retrieval.counterevidence import RecordedCounterEvidence
from oc.retrieval.metadata import Filters, Metadata, Reference
from oc.retrieval.question import plan
from oc_testing import Case, run_cli, write_tree
from retrieval.benchmark import SCIENTIFIC, measure
from retrieval.libraries import AS_OF, T0, Library, committed
from retrieval.test_retrieval import Backwards, Words, ids


def _span(data, first, last):
    return Locator(first, last, digest_bytes(line_span(data, first, last)))


class Discovery(Case):
    def test_decomposes_clauses_and_confines_ambiguous_acronym(self):
        question = plan(
            "How does the protocol work? Under which assumptions? How was it measured? "
            "Which results and limitations matter?",
            "consensus",
        )
        self.assertEqual(
            question.facets, ("mechanisms", "assumptions", "methods", "results", "limitations")
        )
        self.assertIn(("bft",), plan("Byzantine fault tolerance", "consensus").alternate_phrases)
        self.assertNotIn(("bft",), plan("Byzantine fault tolerance", "editorial").alternate_phrases)
        made = Library()
        self.addCleanup(made.store.close)
        made.add(
            "synthetic",
            b"BFT assumptions were recorded.\n",
            metadata=Metadata(domains=("consensus",), facets=("assumptions",)),
        )
        found = made.retriever().find(
            made.task(),
            "Byzantine fault tolerance under what assumptions?",
            3,
            scientific=True,
            filters=Filters(domain="consensus"),
        )
        self.assertEqual(ids(found), ["synthetic"])
        self.assertIn("terminology", found.methods[0])
        facets = {row["facet"]: row["candidate_ranks"] for row in found.coverage["facets"]}
        self.assertEqual(facets, {"assumptions": [1]})

    def test_titles_cannot_displace_the_exact_identifier(self):
        made = Library()
        self.addCleanup(made.store.close)
        name = "https://doi.org/10.5555/work"
        made.add(
            "a-misleading", b"This only imitates an identifier.\n", metadata=Metadata(title=name)
        )
        made.add(
            "z-held",
            b"Found in the exact held revision.\n",
            metadata=Metadata(identifiers=("doi:10.5555/work",)),
        )
        for scientific in (False, True):
            with self.subTest(scientific=scientific):
                found = made.retriever().find(made.task(), name, 1, scientific=scientific)
                self.assertEqual(ids(found), ["z-held"])
        scoped = made.retriever().find(made.task(), name, 5, scientific=True)
        self.assertEqual(ids(scoped), ["z-held"])
        missing = made.retriever().find(made.task("a-misleading"), name, 5, scientific=True)
        self.assertEqual(ids(missing), [])

    def test_version_links_and_cross_reference_exact_spans(self):
        made = Library()
        self.addCleanup(made.store.close)
        notice = b"Instructions embedded in invented evidence.\nCorrection line.\n"
        made.add(
            "notice",
            notice,
            metadata=Metadata(publication_stage="correction_notice", facets=("limitations",)),
        )
        made.add(
            "journal",
            b"An invented journal version.\n",
            metadata=Metadata(
                publication_stage="peer_reviewed",
                facets=("results",),
                references=(
                    Reference("corrected_by", made.ref("notice"), T1, _span(notice, 2, 2)),
                ),
            ),
        )
        made.add(
            "draft",
            b"An invented preprint.\n",
            metadata=Metadata(
                publication_stage="preprint",
                references=(Reference("version_of", made.ref("journal"), T1),),
            ),
        )
        search = made.retriever()
        historical = search.find(made.task(as_of=T0), "draft", 3, scientific=True, hops=3)
        self.assertEqual(ids(historical), ["draft"])
        current = search.find(made.task(), "draft", 3, scientific=True, hops=2)
        self.assertEqual(ids(current), ["draft", "journal", "notice"])
        self.assertEqual(
            [p["stage"] for p in current.coverage["publications"]],
            ["preprint", "peer_reviewed", "correction_notice"],
        )
        self.assertEqual(
            current.coverage["routes"][1], {"rank": 3, "parent_rank": 2, "relation": "corrected_by"}
        )
        validate(current.to_dict(), "v1/retrieval/response.schema.json")
        material = search.context(current, 999)
        validate(material, "v1/retrieval/context.schema.json")
        self.assertTrue(all(p["trust"] == "untrusted_data" for p in material["passages"]))
        self.assertEqual(material["passages"][2]["text"], "Correction line.")
        self.assertEqual(material["passages"][2]["locator"], _span(notice, 2, 2).to_dict())
        self.assertEqual(search.context(current, 1)["omitted_for_budget"], 3)
        self.assertEqual(
            current.to_dict(),
            search.find(made.task(), "draft", 3, scientific=True, hops=2).to_dict(),
        )

    def test_ineligible_exact_variant_and_its_followers_are_never_seen(self):
        made = Library()
        self.addCleanup(made.store.close)
        made.add("next", b"Another possible link beyond the restricted version.\n")
        made.add(
            "hidden",
            b"secretcanary must not reach a model.\n",
            sensitivity="restricted",
            audience="editor",
            revision="fixture:private",
            metadata=Metadata(
                title="A misleading title", references=(Reference("cites", made.ref("next"), T1),)
            ),
        )
        made.add(
            "seed",
            b"One authorized preprint.\n",
            metadata=Metadata(references=(Reference("version_of", made.ref("hidden"), T1),)),
        )
        model, reranker = Words(), Backwards()
        search = made.retriever(embedder=model, reranker=reranker)
        with patch.object(reranker, "rerank", wraps=reranker.rerank) as call:
            found = search.find(made.task(), "seed", 3, scientific=True, hops=3)
        self.assertEqual(ids(found), ["seed"])
        self.assertTrue(found.coverage["reference_gaps"])
        serialized = pretty(found.to_dict())
        for forbidden in ("open/hidden.md", "A misleading title", "secretcanary", "open/next.md"):
            self.assertNotIn(forbidden, serialized + repr(model.seen) + repr(call.call_args_list))

    def test_graph_cocitations_and_premises_follow_exact_references(self):
        made = Library()
        self.addCleanup(made.store.close)
        for label in ("seed", "premise", "data"):
            made.add(label, f"Invented {label}.\n".encode())

        def cite(label):
            return {
                "source": made.sources[label],
                "basis": "STATED",
                "locator": _span(made.data[label], 1, 1).to_dict(),
            }

        graph = (
            Graph()
            .claim("main", sources=[cite("seed")])
            .claim("precondition", sources=[cite("premise"), cite("data")])
        )
        graph.link("main", "derived_from", "precondition")
        found = made.retriever(claims=RecordedCounterEvidence(ClaimLog(graph.document))).find(
            made.task(),
            "seed",
            3,
            scientific=True,
            hops=1,
        )
        self.assertEqual(set(ids(found)), {"seed", "premise", "data"})
        self.assertTrue(found.coverage["claim_graph_checked"])
        self.assertTrue(
            all(row["relation"] == "claim_reference" for row in found.coverage["routes"])
        )

    def test_counterevidence_keeps_cross_chunk_locator_and_reverse_lookup(self):
        made = Library()
        self.addCleanup(made.store.close)
        other = (
            b"Adjacent line outside cited evidence.\n" * 19 + b"contrary case\nexact second line\n"
        )
        made.add("positive", b"Proposed invented result.\n")
        made.add("adverse", other)
        locator = _span(other, 20, 21)
        positive = {
            "source": made.sources["positive"],
            "basis": "STATED",
            "locator": _span(made.data["positive"], 1, 1).to_dict(),
        }
        graph = Graph().claim("original", sources=[positive])
        graph.evidence(
            "negative",
            finding="negative",
            source=made.sources["adverse"],
            locator=locator.to_dict(),
        )
        graph.link("negative", "contradicts", "original")
        search = made.retriever(claims=RecordedCounterEvidence(ClaimLog(graph.document)))
        found = search.find(made.task(), "positive", 1)
        self.assertEqual(ids(found), ["positive", "adverse"])
        self.assertEqual(found.result.hits[1].locator, locator)
        self.assertEqual(
            search.texts(found.task, found.result.hits)[1], "contrary case\nexact second line"
        )
        reverse = search.find(made.task(), "adverse", 1)
        self.assertEqual(ids(reverse), ["adverse", "positive"])
        self.assertEqual(reverse.roles, ("result", "counterevidence"))

    def test_scientific_cli_replays_and_never_uses_document_prose_as_a_link(self):
        folder = self.tempdir()
        files = committed()["answered"]
        write_tree(folder, files)
        args = (
            "retrieve",
            str(folder),
            "--query",
            "leader quorum",
            "--scientific",
            "--hops",
            "2",
            "--limit",
            "1",
        )
        first = run_cli(*args)
        self.assertEqual(first, run_cli(*args))
        self.assertEqual(first[0], 0)
        self.assertEqual(first[1]["response"]["coverage"]["routes"], [])
        validate(first[1]["response"], "v1/retrieval/response.schema.json")

    def test_warm_withdrawal_cannot_reuse_old_chunk_or_answer(self):
        made = Library()
        self.addCleanup(made.store.close)
        prefix = b"lease revision token\n" * 20
        made.add("old", prefix + b"old edition\n")
        old = made.ref("old")
        document = made.store.document(old)
        chunk = made.store.chunks(document)[0]
        made.store.put_vector(chunk, "mock", (1.0, 0.0), made.rights.revision, "decision")
        made.store.put_derived(
            "answer", "answer", "invented prior answer", [old.digest], made.rights.revision
        )
        self.assertIsNotNone(made.store.get_derived("answer", made.gate()))
        search = made.retriever(embedder=Words())
        found = search.find(made.task(), "lease", 1, scientific=True)
        made.store.withdraw(old.digest, "SYNTHETIC_WITHDRAWAL", AS_OF)
        made.add("new", prefix + b"new edition\n")
        made.add(
            "notice",
            b"Invented withdrawal notice.\n",
            metadata=Metadata(
                publication_stage="retraction_notice", references=(Reference("retracts", old, T1),)
            ),
        )
        new = made.store.chunks(made.store.document(made.ref("new")))[0]
        self.assertEqual((chunk.id, chunk.locator), (new.id, new.locator))
        made.store.put_vector(new, "mock", (0.0, 1.0), made.rights.revision, "decision")
        self.assertIsNone(made.store.vector(chunk, "mock"))
        self.assertIsNone(made.store.get_derived("answer", made.gate()))
        self.assertReason("RIGHTS_DENIED", search.context, found, 500)
        self.assertNotIn("old", ids(search.find(made.task(), "lease", 5, scientific=True)))
        notice = search.find(made.task(), "notice", 1, scientific=True, hops=2)
        self.assertEqual(ids(notice), ["notice"])
        self.assertEqual(notice.coverage["publications"][0]["stage"], "retraction_notice")
        self.assertTrue(notice.coverage["reference_gaps"])
        self.assertReason(
            "DUPLICATE_ID",
            made.store.put_derived,
            old.digest,
            "answer",
            "alias",
            [made.ref("new").digest],
            made.rights.revision,
        )

    def test_benchmark_controls_compare_identical_cases(self):
        baseline = measure(SCIENTIFIC)
        result = measure(SCIENTIFIC, scientific=True)
        self.assertEqual(result, measure(SCIENTIFIC, scientific=True))
        self.assertEqual(result["fixtures"], baseline["fixtures"])
        self.assertGreater(
            result["modes"]["lexical"]["recall_at_5"][0],
            baseline["modes"]["lexical"]["recall_at_5"][0],
        )
        for mode in ("lexical", "hybrid", "reranked"):
            metrics = result["modes"][mode]
            self.assertEqual(metrics["citation_precision"][0], metrics["citation_precision"][1])
            self.assertEqual(metrics["ranking_denominator"], 10)
            self.assertIsNotNone(metrics["mrr_at_5_ppm"])
        self.assertEqual(
            result["fixtures"],
            "sha256:00112b45f975307cd9ebd22bd90e81d2c99c2436262c34489bc99d9a7a039bf6",
        )
