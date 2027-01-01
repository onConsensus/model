from __future__ import annotations

from dataclasses import replace
from unittest.mock import patch

import oc_testing
from claims.graphs import (
    AS_OF,
    CLAIM_ID,
    T0,
    T1,
    T2,
    claim,
    decide,
    policy,
    reader,
    reviewed,
    source,
    supported,
)
from claims.reasoning_cases import ROOT, fixture, timeline
from oc.claims.budget import Limits
from oc.claims.graph import ClaimLog
from oc.claims.trace import ClaimGraph, Comparison, Terms
from oc.core.canonical import pretty
from oc.core.interfaces import RightsResult
from oc.core.schema import validate
from oc.review.ledger import ReviewLedger
from oc.rights.policy import RightsPolicy


class TemporalReasoning(oc_testing.Case):
    def timeline_reader(self):
        graph, reviews = timeline()
        ledger = ReviewLedger(reviews)
        rights = RightsPolicy(policy(), ledger)
        return graph, ClaimGraph(ClaimLog(graph.document), ledger, Terms(rights, rights.revision))

    def test_exact_multistep_paths_and_distinct_replication_states(self):
        graph, view = self.timeline_reader()
        at = T0
        # The reviews arrive at T1, but the complete recorded support chain is already visible.
        trace = view.trace("conclusion", at, explain=True)
        validate(trace, "v1/claims/trace.schema.json")
        chain = trace["reasoning"]
        nodes = {item["digest"]: item for item in chain["nodes"]}
        paths = {item["digest"]: item for item in chain["paths"]}
        root = graph.digests["conclusion"]
        middle = graph.digests["intermediate"]
        base = graph.document["entries"][0]["body"]
        base_digest = next(
            digest for digest, row in nodes.items() if row.get("claim_id") == base["claim_id"]
        )
        self.assertEqual(paths[middle]["via"], root)
        self.assertEqual(paths[base_digest]["via"], middle)
        self.assertEqual(paths[graph.digests["run-a"]]["via"], base_digest)
        self.assertEqual(paths[graph.digests["run-b"]]["relation"], "reproduces")
        self.assertEqual(nodes[root]["support_basis"], "inferred")
        self.assertEqual(nodes[base_digest]["support_basis"], "direct")
        for field in ("evidence", "review", "approval", "publication", "dispute"):
            self.assertIn(field, nodes[root]["states"])
        self.assertTrue(any(row["kind"] == "assumption" for row in nodes.values()))
        self.assertTrue(any(row.get("locator") for row in nodes.values()))
        self.assertEqual(trace, view.trace("conclusion", at, explain=True))

    def test_changed_assumptions_and_counterevidence_propagate(self):
        graph, view = self.timeline_reader()
        trace = view.trace("conclusion", T2, explain=True)
        node = next(
            row
            for row in trace["reasoning"]["nodes"]
            if row["digest"] == graph.digests["conclusion"]
        )
        self.assertEqual(trace["status"], "NO_DECISION")
        self.assertEqual(node["states"]["dispute"], "NONE")
        self.assertTrue({"DISPUTED", "SUPERSEDED"} <= set(node["dependency_conditions"]))
        self.assertIn(
            graph.digests["negative"], {row["digest"] for row in trace["reasoning"]["nodes"]}
        )
        matched = view.trace(CLAIM_ID, T2, comparison=Comparison(T0))["comparison"]
        self.assertEqual(matched["status"], "DIFFERENT_SCOPE")
        self.assertEqual(
            matched["assumption_changes"], [{"assumption_id": "clocks", "change": "reworded"}]
        )
        self.assertNotIn(
            graph.digests["negative"], pretty(view.trace("conclusion", T0, explain=True))
        )

    def test_mathematical_result_cannot_inherit_an_experimental_conclusion(self):
        graph = supported().claim("theorem", nature="theorem")
        graph.link("theorem", "derived_from", CLAIM_ID)
        trace = reader(graph).trace("theorem", AS_OF, explain=True)
        self.assertEqual(trace["reasoning"]["nodes"][0]["kind"], "mathematical_result")
        self.assertIn("CLAIMS_INFERENCE_UNVERIFIED", trace["gaps"])
        self.assertEqual(trace["status"], "NO_DECISION")

    def test_replication_is_not_promoted_to_a_direct_reproduction(self):
        graph = supported().claim("restatement").link("restatement", "derived_from", CLAIM_ID)
        trace = reader(graph, reviewed(graph, CLAIM_ID, "restatement")).trace(
            "restatement",
            AS_OF,
            explain=True,
        )
        self.assertEqual(trace["reasoning"]["nodes"][0]["replication"], "INHERITED")
        self.assertEqual(trace["states"]["evidence"], "SUPPORTED")
        rows = {node.get("claim_id"): node for node in trace["reasoning"]["nodes"]}
        self.assertEqual(rows[CLAIM_ID]["replication"], "DIRECT_CONFIRMED")

    def test_contradiction_disputes_both_sides_without_selecting_one(self):
        graph = supported().claim("alternate").link("alternate", "contradicts", CLAIM_ID, T1)
        view = reader(graph, reviewed(graph, CLAIM_ID, "alternate"))
        self.assertEqual(view.trace(CLAIM_ID, T0)["states"]["dispute"], "NONE")
        for name, other in ((CLAIM_ID, "alternate"), ("alternate", CLAIM_ID)):
            trace = view.trace(name, T1, explain=True)
            self.assertEqual(trace["outcome"], "disputed")
            self.assertIn(other, [item.get("claim_id") for item in trace["reasoning"]["nodes"]])

    def test_confirmed_retraction_reaches_older_revisions_without_rewriting_history(self):
        graph = supported()
        old = graph.digests[CLAIM_ID]
        graph.claim(at=T1, revision=2, previous_revision=old)
        ledger = reviewed(graph)
        receipt = decide(ledger, "owner", "claim_retraction", graph.digests[CLAIM_ID], T2)
        graph.status(CLAIM_ID, "retracted", T2, receipt)
        view = reader(graph, ledger)
        self.assertEqual(view.trace(CLAIM_ID, T2, revision_digest=old)["outcome"], "retracted")
        self.assertEqual(view.trace(CLAIM_ID, T0, revision_digest=old)["states"]["dispute"], "NONE")

    def test_circular_replication_is_rejected(self):
        graph = supported()
        self.assertReason("CLAIMS_CYCLE", graph.link, "run-a", "reproduces", "run-b")

    def test_depth_and_work_limits_refuse_partial_answers(self):
        graph = supported().claim("a").claim("b").claim("root")
        graph.link("a", "derived_from", CLAIM_ID).link("b", "derived_from", "a")
        graph.link("root", "derived_from", "a").link("root", "derived_from", "b")
        view = reader(graph, reviewed(graph, CLAIM_ID, "a", "b", "root"))
        for limits in (Limits(max_depth=2), Limits(max_claims=2), Limits(max_work=7)):
            with self.subTest(limits=limits):
                trace = view.trace("root", AS_OF, explain=True, limits=limits)
                self.assertEqual(trace["gaps"], ["CLAIMS_TRAVERSAL_LIMIT"])
                self.assertEqual(trace["status"], "NO_DECISION")
                self.assertIsNone(trace["claim"])
                self.assertNotIn("reasoning", trace)
                validate(trace, "v1/claims/trace.schema.json")
        accepted = view.trace("root", AS_OF, explain=True, limits=Limits(max_depth=3))
        self.assertEqual(accepted["status"], "ANSWERED")

    def test_hidden_intermediate_blocks_reasoning_and_comparison_disclosure(self):
        graph = supported()
        closed = claim()["sources"][0] | {"source": source("private", path="closed/canary.json")}
        graph.claim("hidden", sources=[closed]).link("hidden", "derived_from", CLAIM_ID)
        graph.claim("second").link("second", "derived_from", "hidden")
        trace = reader(graph).trace(
            "second", AS_OF, explain=True, comparison=Comparison(AS_OF, "hidden")
        )
        serialized = pretty(trace)
        self.assertNotIn("closed/canary.json", serialized)
        self.assertNotIn(graph.digests["hidden"], serialized)
        self.assertNotIn(graph.digests["run-a"], serialized)
        self.assertEqual(trace["reasoning"]["nodes"][0]["dependency_conditions"], ["WITHHELD"])
        self.assertEqual(trace["comparison"]["status"], "UNRESOLVED")

    def test_reauthorization_refuses_a_withdrawal_during_a_cached_read(self):
        graph = supported()
        ledger = ReviewLedger(reviewed(graph).document)
        rights = RightsPolicy(policy(), ledger)
        original = rights.evaluate
        observed = set()
        revoke_on_repeat = False

        def changing(subject, span, action, audience, as_of, revision):
            result = original(subject, span, action, audience, as_of, revision)
            key = subject, span
            if revoke_on_repeat and key in observed and subject.source_id == "run-a":
                result = replace(result, result=RightsResult.DENY)
            observed.add(key)
            return result

        view = ClaimGraph(ClaimLog(graph.document), ledger, Terms(rights, rights.revision))
        with patch.object(rights, "evaluate", side_effect=changing):
            self.assertEqual(view.trace(CLAIM_ID, AS_OF, explain=True)["status"], "ANSWERED")
            observed.clear()
            revoke_on_repeat = True
            after = view.trace(CLAIM_ID, AS_OF, explain=True)
        self.assertEqual(after["gaps"], ["CLAIMS_RIGHTS_CHANGED"])
        self.assertEqual(after["status"], "NO_DECISION")
        self.assertNotIn("run-a", pretty(after))
        validate(after, "v1/claims/trace.schema.json")

    def test_committed_fixture_and_cli_replay(self):
        self.assertEqual(oc_testing.read_tree(ROOT), fixture())
        args = ("claim", "conclusion", str(ROOT), "--as-of", T2, "--explain", "--compare-at", T0)
        code, result = oc_testing.run_cli(*args)
        self.assertEqual(code, 4)
        self.assertIn("reasoning", result)
        self.assertEqual((code, result), oc_testing.run_cli(*args))
        code, result = oc_testing.run_cli(*args, "--max-work", "1")
        self.assertEqual((code, result["gaps"]), (4, ["CLAIMS_TRAVERSAL_LIMIT"]))
