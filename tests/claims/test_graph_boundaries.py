import copy
import json

from claims.graphs import (
    AS_OF,
    CLAIM_ID,
    T1,
    T2,
    claim,
    decide,
    reader,
    reviewed,
    source,
    supported,
)
from claims.graphs import (
    DocumentedGraph as Graph,
)
from claims.test_claims import Tracing
from oc.claims.graph import FORMAT, ClaimLog
from oc.claims.reasons import ClaimsReason as R
from oc.claims.trace import RecordedClaims
from oc.core.canonical import digest_bytes, load_file, pretty
from oc.core.errors import Reason
from oc.review.log import entry_digest
from oc_testing import FIXTURES, Case, run_cli


class History(Tracing):
    def test_revision_keeps_objections_in_the_trace_and_retrieval(self) -> None:
        graph = supported().evidence("run-c", T1, finding="negative")
        graph.link("run-c", "contradicts", CLAIM_ID, T1)
        original = graph.digests[CLAIM_ID]
        old = self.trace(graph, reviewed(graph), T1)
        graph.claim(at=T2, revision=2, previous_revision=original)
        current = graph.digests[CLAIM_ID]
        graph.link("run-a", "supports", CLAIM_ID, T2)
        ledger = reviewed(graph)
        view = reader(graph, ledger)
        self.assertEqual(self.trace(graph, reviewed(graph), T1)["outcome"], old["outcome"])
        traced = view.trace(CLAIM_ID, AS_OF)
        self.assertEqual(traced["outcome"], "disputed")
        self.assertIn(
            {"relation": "contradicts", "source": graph.digests["run-c"], "target": original},
            traced["evidence_links"],
        )
        self.assertEqual(
            view.contradicting_sources(source("run-a")["digest"], AS_OF),
            (source("run-c")["digest"],),
        )
        settled = decide(ledger, "owner", "dispute_resolution", current, T2)
        graph.status(CLAIM_ID, "resolved", T2, settled)
        trace = self.trace(graph, ledger)
        self.assertEqual(trace["states"]["dispute"], "NONE")
        self.assertEqual([item["evidence_id"] for item in trace["contradicting"]], ["run-c"])
        graph.evidence("run-d", T2, finding="negative").link("run-d", "contradicts", CLAIM_ID, T2)
        self.assertEqual(self.trace(graph, ledger)["outcome"], "disputed")

    def test_an_obsolete_revision_cannot_settle_current_objections(self) -> None:
        graph = supported()
        old = graph.digests[CLAIM_ID]
        graph.claim(at=T1, revision=2, previous_revision=old)
        graph.evidence("run-c", T2, finding="negative").link("run-c", "disputes", CLAIM_ID, T2)
        ledger = reviewed(graph)
        approval = decide(ledger, "owner", "dispute_resolution", old, T2)
        graph.digests["historical"] = old
        graph.status("historical", "resolved", T2, approval)
        self.assertEqual(self.trace(graph, ledger)["outcome"], "disputed")

    def test_settled_failed_replication_is_not_reopened_by_reusing_the_same_support(self) -> None:
        graph = supported().evidence("run-c", T1, finding="negative")
        graph.link("run-c", "reproduces", "run-a", T1)
        old = graph.digests[CLAIM_ID]
        ledger = reviewed(graph)
        signed = decide(ledger, "owner", "dispute_resolution", old, T1)
        graph.status(CLAIM_ID, "resolved", T1, signed)
        graph.claim(at=T2, revision=2, previous_revision=old)
        graph.link("run-a", "supports", CLAIM_ID, T2)
        trace = self.trace(graph, ledger)
        self.assertEqual(trace["states"]["dispute"], "NONE")
        self.assertEqual([item["evidence_id"] for item in trace["contradicting"]], ["run-c"])
        graph.link("run-c", "reproduces", "run-a", T2)
        self.assertEqual(self.trace(graph, ledger)["outcome"], "disputed")

    def test_retraction_survives_revision(self) -> None:
        graph = supported()
        ledger = reviewed(graph)
        old = graph.digests[CLAIM_ID]
        receipt = decide(ledger, "owner", "claim_retraction", old, T1)
        graph.status(CLAIM_ID, "retracted", T1, receipt)
        graph.claim(at=T2, revision=2, previous_revision=old)
        answer = self.trace(graph, ledger)
        self.assertEqual(answer["outcome"], "retracted")
        self.assertIn(Reason.CLAIM_WITHDRAWN, answer["gaps"])
        view = RecordedClaims(reader(graph, ledger), "graph").claim(CLAIM_ID, AS_OF)
        self.assertEqual(view.state, "withdrawn")

    def test_exact_revision_and_graph_head(self) -> None:
        graph = supported()
        old = graph.digests[CLAIM_ID]
        graph.claim(at=T2, revision=2, previous_revision=old)
        view = reader(graph, reviewed(graph))
        historical = view.trace(CLAIM_ID, T1, revision_digest=old)
        self.assertEqual(historical["revision_digest"], old)
        stale = view.trace(CLAIM_ID, AS_OF, revision_digest=old)
        self.assertIn(R.CLAIMS_SUPERSEDED, stale["gaps"])
        self.assertReason(
            Reason.CLAIM_UNKNOWN,
            view.trace,
            CLAIM_ID,
            T1,
            revision_digest=graph.digests[CLAIM_ID],
        )
        document = copy.deepcopy(graph.document)
        head = entry_digest(FORMAT, document["project"], document["entries"][-1])
        self.assertEqual(ClaimLog(document, expected_head=head).head, head)
        document["entries"].pop()
        self.assertReason(R.CLAIMS_LOG_BROKEN, ClaimLog, document, expected_head=head)

    def test_append_order_cannot_rewrite_an_in_memory_snapshot(self) -> None:
        graph = supported()
        view = reader(graph, reviewed(graph))
        before = view.trace(CLAIM_ID, AS_OF)
        graph.document["entries"][0]["body"]["statement"] = "Untrusted replacement"
        before["claim"]["sources"][0]["source"]["path"] = "Untrusted replacement"
        self.assertNotIn("Untrusted replacement", json.dumps(view.trace(CLAIM_ID, AS_OF)))


class Evidence(Tracing):
    def test_a_withheld_failed_replication_still_disputes(self) -> None:
        graph = supported().evidence(
            "run-hidden",
            T1,
            finding="negative",
            source=source("run-hidden", path="closed/c.json"),
        )
        graph.link("run-hidden", "reproduces", "run-a", T1)
        view = reader(graph, reviewed(graph))
        traced = view.trace(CLAIM_ID, AS_OF)
        self.assertEqual((traced["outcome"], traced["withheld"]), ("disputed", True))
        self.assertEqual(traced["contradicting"], [])
        self.assertNotIn("run-hidden", json.dumps(traced))
        self.assertEqual(RecordedClaims(view, "record").claim(CLAIM_ID, AS_OF).state, "disputed")

    def test_a_reproduction_needs_a_distinct_evidence_source(self) -> None:
        for second in (source("run-b", "repository_file"), source("run-a")):
            with self.subTest(source=second):
                graph = Graph().claim().evidence("run-a").evidence("run-b", source=second)
                graph.link("run-a", "supports", CLAIM_ID).link("run-b", "reproduces", "run-a")
                trace = self.trace(graph, reviewed(graph))
                self.assertEqual(trace["status"], "NO_DECISION")
                self.assertIn(R.CLAIMS_NOT_REPRODUCED, trace["gaps"])
                self.assertNotEqual(trace["states"]["evidence"], "REPRODUCED")
        graph = supported()
        trace = self.trace(graph, reviewed(graph))
        self.assertEqual(trace["supporting"][0]["same_result_as"], ["run-b"])
        self.assertEqual(trace["reproducing"][0]["same_result_as"], ["run-a"])
        self.assertEqual(trace["supporting"][0]["locator"]["end_line"], 2)

    def test_one_run_can_record_multiple_results_without_gaining_independence(self) -> None:
        graph = Graph().claim().evidence("run-a", run_id="run-a", package_id="package-a")
        graph.evidence(
            "other-result",
            run_id="run-a",
            package_id="package-a",
            result_digest=digest_bytes(b"different synthetic result"),
        )
        graph.link("run-a", "supports", CLAIM_ID).link("other-result", "reproduces", "run-a")
        self.assertIn(
            R.CLAIMS_REPRODUCTION_NOT_INDEPENDENT,
            self.trace(graph, reviewed(graph))["gaps"],
        )

    def test_claim_text_and_locators_are_withheld_on_a_span_denial(self) -> None:
        item = claim()["sources"][0]
        document = load_file(FIXTURES / "claims" / "supported" / "policy.json")
        document["scopes"][0]["spans"] = [{
            "path": item["source"]["path"], "digest": item["source"]["digest"],
            "start_line": 1, "end_line": 1, "instruments": ["closed"],
        }]  # fmt: skip
        graph = supported(statement="PRIVATE synthetic claim wording")
        view = reader(graph, reviewed(graph), document=document)
        traced = view.trace(CLAIM_ID, AS_OF)
        self.assertIsNone(traced["claim"])
        self.assertTrue(traced["withheld"])
        self.assertNotIn("PRIVATE", json.dumps(traced))
        self.assertNotIn(item["locator"]["span_digest"], json.dumps(traced))
        self.assertReason(
            Reason.RIGHTS_DENIED, RecordedClaims(view, "record").claim, CLAIM_ID, AS_OF
        )

    def test_derived_premise_change_and_missing_evidence_are_explicit(self) -> None:
        assumptions = [{"assumption_id": "clocks", "statement": "Clocks drift.", "state": "tested"}]
        graph = (
            supported()
            .claim("derived", assumptions=assumptions)
            .link("derived", "derived_from", CLAIM_ID)
        )
        trace = self.trace(graph, reviewed(graph, CLAIM_ID, "derived"), claim_id="derived")
        self.assertIn(R.CLAIMS_PREMISE_CHANGED, trace["gaps"])
        self.assertEqual(trace["dependencies"][0]["revision_digest"], graph.digests[CLAIM_ID])
        graph = supported(assumptions=assumptions)
        trace = self.trace(graph, reviewed(graph))
        self.assertIn(R.CLAIMS_ASSUMPTION_UNVERIFIED, trace["gaps"])
        self.assertEqual(trace["status"], "NO_DECISION")

    def test_negative_proportion_numerators_and_invalid_proportion_units(self) -> None:
        obj = claim()["object"] | {"unit": "milliseconds", "value": "0.95"}
        graph = supported(object=obj, uncertainty=None)
        self.assertIn(R.CLAIMS_UNIT_MISMATCH, self.trace(graph, reviewed(graph))["gaps"])
        graph = (
            Graph()
            .claim()
            .evidence(
                "run-a",
                measurement={"value": "95", "unit": "percent", "numerator": -38, "denominator": 40},
            )
            .link("run-a", "supports", CLAIM_ID)
        )
        self.assertIn(R.CLAIMS_VALUE_INVALID, self.trace(graph)["gaps"])


class Command(Case):
    def test_missing_policy_and_reviews_abstain_without_exposing_claim(self) -> None:
        root = self.tempdir()
        fixture = FIXTURES / "claims" / "supported"
        (root / "graph.json").write_text(pretty(load_file(fixture / "graph.json")))
        args = ("claim", CLAIM_ID, str(root), "--as-of", AS_OF)
        code, trace = run_cli(*args)
        self.assertEqual((code, trace["status"]), (4, "NO_DECISION"))
        self.assertIsNone(trace["claim"])
        self.assertIn(Reason.RIGHTS_UNKNOWN, trace["gaps"])
        self.assertIn(R.CLAIMS_REVIEW_PENDING, trace["gaps"])
        code, trace = run_cli(*args, "--graph-head", digest_bytes(b"synthetic stale graph"))
        self.assertEqual((code, trace["error"]["code"]), (3, R.CLAIMS_LOG_BROKEN))
