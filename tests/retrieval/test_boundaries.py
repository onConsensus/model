"""Security, versioned interfaces and deterministic development measurements."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from citations.sources import AS_OF as CITED_AT
from citations.sources import CONF, FOLDER, HELD, files, policy, text
from claims.graphs import Graph
from literature.test_literature import corpus
from oc.bibliography.library import load_library
from oc.citations.article import read_article
from oc.citations.check import Checker
from oc.citations.sources import SourceText
from oc.claims.graph import ClaimLog
from oc.core.canonical import digest_bytes
from oc.core.contracts import Locator, SourceRef
from oc.core.interfaces import Action
from oc.core.offline import SnapshotPolicy
from oc.core.paths import line_span
from oc.literature.search import Search
from oc.retrieval.counterevidence import RecordedCounterEvidence
from oc.retrieval.gate import Gate
from oc.retrieval.metadata import Filters, Metadata
from oc.retrieval.retriever import LocalRetriever
from oc.retrieval.store import Store
from oc_testing import Case
from retrieval.benchmark import measure
from retrieval.libraries import AS_OF, LEASE, REPOSITORY, REVISION, T0, Library, library
from retrieval.test_retrieval import Backwards, Index, Words, codes, ids


class SearchBoundaries(Case):
    def test_title_doi_metadata_filters_and_identical_copy(self) -> None:
        made = Library()
        made.add(
            "primary",
            LEASE,
            metadata=Metadata(
                title="Distinct Held Edition",
                identifiers=("doi:10.5555/hold.v1",),
                domains=("consensus",),
                methodologies=("simulation",),
                assumptions=("bounded delay", "crash faults"),
                evidence_status="observed",
            ),
        )
        made.add("same-bytes", LEASE)
        search = made.retriever()
        for query in ("Distinct Held Edition", "https://doi.org/10.5555/HOLD.V1"):
            found = search.find(made.task(), query, 5)
            self.assertEqual(ids(found), ["primary"])
        found = search.find(
            made.task(),
            "leader",
            5,
            filters=Filters(REVISION, "Consensus", "Simulation", ("bounded delay",), "observed"),
        )
        self.assertEqual(ids(found), ["primary"])
        for filters in (Filters(assumptions=("asynchrony",)), Filters(revision="fixture:stale")):
            self.assertEqual(ids(search.find(made.task(), "leader", 5, filters=filters)), [])

    def test_filter_changes_do_not_reuse_warm_lexical_positions(self) -> None:
        made = library()
        made.add("same", LEASE, metadata=Metadata(domains=("consensus",)))
        search = made.retriever()
        for domain, expected in ((None, ["lease", "same"]), ("consensus", ["same"])):
            opts = Filters(domain=domain)
            first = search.find(made.task(), "renews", 5, filters=opts)
            self.assertEqual(ids(first), expected)
            self.assertEqual(
                first.to_dict(), search.find(made.task(), "renews", 5, filters=opts).to_dict()
            )

    def test_disputed_status_and_sourceless_objection_abstain(self) -> None:
        made = library()
        base = Graph().claim().evidence("run-a", source=made.sources["lease"])
        base.link("run-a", "supports", "one-leader-rate")
        status = base.status("one-leader-rate", "disputed")
        other = Graph().claim().evidence("run-a", source=made.sources["lease"])
        other.link("run-a", "supports", "one-leader-rate")
        other.claim("other", sources=[]).link("other", "contradicts", "one-leader-rate")
        for graph in (status, other):
            index = RecordedCounterEvidence(ClaimLog(graph.document))
            result = made.retriever(claims=index).find(made.task(), "leader", 1)
            self.assertEqual(result.receipt("0").status.value, "NO_DECISION")
            self.assertIn("RETRIEVAL_COUNTEREVIDENCE_INCOMPLETE", codes(result))

    def test_scientific_filter_keeps_opposing_findings(self) -> None:
        made = Library()
        made.add("base", LEASE, metadata=Metadata(methodologies=("simulation",)))
        made.add("against", b"An independent observation disagreed.\n")
        graph = Graph().claim().evidence("base-run", source=made.sources["base"])
        graph.evidence("against-run", source=made.sources["against"], finding="negative")
        graph.link("base-run", "supports", "one-leader-rate")
        graph.link("against-run", "reproduces", "base-run")
        search = made.retriever(claims=RecordedCounterEvidence(ClaimLog(graph.document)))
        found = search.find(made.task(), "leader", 1, filters=Filters(methodology="simulation"))
        self.assertEqual(
            (ids(found), found.roles), (["base", "against"], ("result", "counterevidence"))
        )

    def test_stale_index_prevents_lexical_and_vector_work(self) -> None:
        made, model = library(), Words()
        index = Index({"open/lease.md": LEASE})
        index.revision = "fixture:old"
        found = made.retriever(indexes={REPOSITORY: index}, embedder=model).find(
            made.task("lease"), "leader", 5
        )
        self.assertEqual(ids(found), [])
        self.assertIn("EVIDENCE_STALE", codes(found))
        self.assertEqual(model.seen, [])

    def test_embedding_refusal_also_excludes_model_reranking(self) -> None:
        made, reranker = library(), Backwards()
        made.document["instruments"][0]["permits"]["embed"] = "DENY"
        with patch.object(reranker, "rerank", wraps=reranker.rerank) as call:
            found = made.retriever(reranker=reranker).find(made.task(), "leader", 5)
        self.assertEqual(ids(found), ["lease"])
        call.assert_not_called()

    def test_a_warm_vector_model_outage_still_uses_words(self) -> None:
        made, model = library(), Words()
        self.assertEqual(
            ids(made.retriever(embedder=model).find(made.task(), "skew", 1)), ["clock"]
        )
        with patch.object(model, "embed", side_effect=ConnectionError("private diagnostic")):
            found = made.retriever(embedder=model).find(made.task(), "skew", 1)
        self.assertEqual(ids(found), [])
        self.assertIn("RETRIEVAL_VECTOR_UNAVAILABLE", codes(found))

    def test_read_locator_checks_full_span_and_digest(self) -> None:
        made = Library()
        data = ("first\n" * 20 + "last\n").encode()
        made.add("long", data)
        source = made.ref("long")
        span = line_span(data, 20, 21)
        correct = Locator(20, 21, digest_bytes(span))
        search = made.retriever()
        self.assertEqual(search.read_locator(made.task(), source, correct), span)
        self.assertReason(
            "EVIDENCE_MISSING",
            search.read_locator,
            made.task(),
            source,
            replace(correct, span_digest=digest_bytes(b"wrong")),
        )
        made.store.withdraw(source.digest, "SYNTHETIC_TEST", AS_OF)
        self.assertReason("EVIDENCE_MISSING", search.read_locator, made.task(), source, correct)

    def test_refused_chunks_do_not_enter_match_or_embedding_jobs(self) -> None:
        made, model = library(), Words()
        made.add("inner", b"canary\n", sensitivity="restricted", audience="editor")
        document = made.store.document(made.ref("inner"))
        assert document is not None
        (blocked,) = made.store.chunks(document)
        with patch.object(made.store, "matching", wraps=made.store.matching) as matching:
            made.retriever(embedder=model).find(made.task(), "leader", 5)
        self.assertNotIn(blocked, matching.call_args.args[0])
        self.assertFalse(any("canary" in value for value in model.seen))


class PersistentPolicy(Case):
    def test_reconciled_policy_withdrawal_erases_derivatives_and_fts_text(self) -> None:
        with TemporaryDirectory() as folder:
            directory = Path(folder)
            made = Library(Store(directory))
            data = b"quorum canary urnadehort\n"
            made.add("record", data, metadata=Metadata(title="Private utterance"))
            model = Words()
            self.assertEqual(
                ids(made.retriever(embedder=model).find(made.task(), "quorum", 1)), ["record"]
            )
            ref = made.ref("record")
            document = made.store.document(ref)
            assert document is not None
            (chunk,) = made.store.chunks(document)
            self.assertIsNotNone(made.store.vector(chunk, model.model_id))
            note, answer = [digest_bytes(word) for word in (b"snip", b"answer")]
            made.store.put_derived(
                note, "snippet", "localcanary", [ref.digest], made.rights.revision
            )
            made.store.put_derived(answer, "answer", "cachedcanary", [note], made.rights.revision)
            made.document["withdrawals"].append(
                {
                    "withdrawal_id": "fixture-policy-removal",
                    "repository": REPOSITORY,
                    "paths": [],
                    "digests": [ref.digest],
                    "grants": [],
                    "reason_code": "HOLDER_REQUEST",
                }
            )
            try:
                # The rights contract requires an explicit scope for digest exclusions.
                self.assertReason("RIGHTS_POLICY_INVALID", made.gate)
                made.document["withdrawals"][-1]["digest_scope"] = "whole_source"
                self.assertEqual(
                    ids(made.retriever(embedder=model).find(made.task(), "quorum", 1)), []
                )
                made.store.reconcile(made.gate())
                self.assertIsNone(made.store.document(ref))
                self.assertIsNone(made.store.vector(chunk, model.model_id))
                self.assertIsNone(made.store.get_derived(answer, made.gate()))
            finally:
                made.store.close()
            for file in directory.glob("*.sqlite3"):
                content = file.read_bytes()
                for canary in (
                    b"urnadehort",
                    b"Private utterance",
                    b"localcanary",
                    b"cachedcanary",
                    b"urnadehort".hex().encode(),
                ):
                    self.assertNotIn(canary, content)


class Compatibility(Case):
    def local(
        self, source: SourceRef, data: bytes, metadata: Metadata, as_of: str, rules: dict[str, Any]
    ) -> tuple[LocalRetriever, Any]:
        made = Library()
        made.sources[source.source_id] = source.to_dict()
        actions = ["acquire", "store", "index", "retrieve_local"]
        rights = SnapshotPolicy(
            rules
            | {
                "rules": [
                    r
                    for r in rules["rules"]
                    if r["source_id"] != source.source_id or r["action"] not in actions
                ]
                + [
                    {
                        "source_id": source.source_id,
                        "action": action,
                        "result": "ALLOW",
                        "expires": "2027-01-01T00:00:00Z",
                    }
                    for action in actions
                ]
            }
        )
        task = made.task(as_of=as_of, policy_revision=rights.revision, actor_role="editor")
        self.addCleanup(made.store.close)
        gate = Gate(rights, rights.revision, task.actor_role, as_of)
        self.assertEqual(
            made.store.admit(
                source,
                lambda: data,
                gate,
                recorded_at=T0,
                purposes=[task.purpose],
                metadata=metadata,
            ),
            (),
        )
        return LocalRetriever(made.store, rights), task

    def test_literature_uses_semantic_holding_without_changing_bibliography_priority(self) -> None:
        material = corpus()
        held = material.library.holdings["doi:10.5555/lit.cross"].source
        search, task = self.local(
            held,
            b"synthetic copy of cross",
            Metadata(identifiers=("doi:10.5555/lit.cross",)),
            material.library.as_of,
            policy(),
        )
        ranked = Search(material, retriever=search, task=task).run("10.5555/lit.wait cross")
        self.assertEqual(
            [row["work"] for row in ranked["rows"]],
            ["doi:10.5555/lit.wait", "doi:10.5555/lit.cross"],
        )

    def test_citation_checks_the_held_edition_independently_of_retrieval(self) -> None:
        held = SourceRef.from_dict(HELD)
        search, task = self.local(
            held,
            b"synthetic conference paper",
            Metadata(identifiers=(CONF,)),
            CITED_AT,
            policy(),
        )
        (hit,) = search.retrieve(task, "https://doi.org/10.5555/TIDE.2025.7", 1).hits
        self.assertEqual(
            search.read_locator(task, hit.source, hit.locator), b"synthetic conference paper"
        )
        material = load_library(FOLDER, CITED_AT)
        article = read_article(files()["article.md"])
        self.assertEqual(
            search.rights.evaluate(
                hit.source,
                hit.locator,
                Action.RETRIEVE_LOCAL,
                task.actor_role,
                task.as_of,
                task.policy_revision,
            ).result.value,
            "ALLOW",
        )
        for digest, expected in (
            (held.digest, "verified_locator"),
            (digest_bytes(b"elsewhere"), "wrong_version"),
        ):
            report = Checker(
                material,
                {CONF: SourceText(text(digest=digest))},
                search.rights,
                task.policy_revision,
            ).dossier(article)
            first = report["citations"][0]
            self.assertEqual(first["outcome"], expected)
            self.assertEqual(first["support_code"], "CITATIONS_SUPPORT_PENDING")


class Benchmark(Case):
    def test_fixed_development_set_replays(self) -> None:
        result = measure()
        self.assertEqual(result, measure())
        self.assertEqual(
            result["fixtures"],
            "sha256:4325604e1d1fa4a62c1493319dcd8d1ff09e1bd8c26f9ca4384e132e50a783a5",
        )
        self.assertEqual(result["modes"]["hybrid"]["recall_at_5"], [19, 19])
        self.assertEqual(result["modes"]["hybrid"]["citation_precision"], [19, 19])
        self.assertEqual(result["modes"]["hybrid"]["exact_result_sets"], [20, 20])
