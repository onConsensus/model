import json

import oc_testing
from claims.graphs import evidence
from oc.claims.graph import ClaimLog, append, evidence_digest, new_graph
from oc.claims.trace import ClaimGraph, Terms
from oc.core.interfaces import RightsDecision, RightsResult
from oc.core.schema import validate
from oc.crypto.support import catalog as primitives
from oc.formal.claims import dossier_export
from oc.formal.commands import library
from oc.systems.catalog import Catalog, catalog
from oc.systems.claims import card_export
from oc.systems.evidence import Register
from oc.systems.graph import extend
from systems import cases
from systems.cases import FAR, T0, T1

SAFETY, QUORUM = "systems.lantern.safety", "systems.lantern.quorum"
PROGRESS = "systems.lantern.progress"
POLICY = "sha256:" + "0" * 64


class Permit:
    def evaluate(self, source, locator, action, audience, as_of, policy_revision):
        return RightsDecision(RightsResult.ALLOW, policy_revision, POLICY)


def export(document=None, *wanted):
    found = Catalog(document or cases.catalog(), Register(cases.evidence()))
    return card_export(found, "systems", wanted)


def bodies(graph, kind):
    return [entry["body"] for entry in graph["entries"] if entry["kind"] == kind]


class Export(oc_testing.Case):
    def setUp(self):
        self.graph, self.report = extend(new_graph(), export(), T0, FAR)

    def current(self, claim_id, graph=None, at=T1):
        return ClaimLog(graph or self.graph).current(claim_id, at)

    def trace(self, claim_id, graph=None, at=T1):
        log = ClaimLog(graph or self.graph)
        result = ClaimGraph(log, None, Terms(Permit(), POLICY)).trace(claim_id, at)
        validate(result, "v1/claims/trace.schema.json")
        return result

    def test_a_cited_statement_is_never_supported(self):
        trace = self.trace(SAFETY)
        self.assertEqual(trace["outcome"], "insufficient_evidence")
        self.assertEqual(trace["states"]["evidence"], "SOURCED")
        self.assertLessEqual({"CLAIMS_STILL_HYPOTHESIS", "EVIDENCE_MISSING"}, set(trace["gaps"]))
        # No kind of entry that could count as support, approval or publication is written.
        self.assertEqual({e["kind"] for e in self.graph["entries"]}, {"claim"})

    def test_a_guarantee_carries_its_assumptions(self):
        claim = self.current(SAFETY).body
        self.assertEqual(
            [item["assumption_id"] for item in claim["assumptions"]],
            ["fault_model", "safety_timing", "membership", "quorum"],
        )
        self.assertEqual(claim["object"], {"type": "boolean", "value": "true", "unit": None})
        self.assertEqual(self.current(QUORUM).body["object"]["value"], "MAJORITY")
        missing = self.current("systems.beacon.progress").body
        self.assertIn("Assumptions not recorded: progress_timing.", missing["qualifier"])

    def test_gaps_are_reported_and_not_claimed(self):
        self.assertIn(
            {"item": "systems.lantern.cost", "reason_code": "SYSTEMS_NOT_RECORDED"},
            self.report["omitted"],
        )
        self.assertNotIn("systems.lantern.cost", self.report["added"])

    def test_an_implementation_gets_only_what_it_documents(self):
        names = [n for n in self.report["added"] if n.startswith("systems.impl.lantern.")]
        self.assertEqual(names, ["systems.impl.lantern.quorum"])
        self.assertEqual(self.current(names[0]).body["subject"]["type"], "implementation")

    def test_exporting_again_adds_nothing(self):
        again, report = extend(self.graph, export(), T1, FAR)
        self.assertEqual(again, self.graph)
        self.assertEqual(report["unchanged"], self.report["added"])
        # A longer validity is a decision, so it is recorded.
        _, report = extend(self.graph, export(), T1, "2028-01-01T00:00:00Z")
        self.assertEqual(report["revised"], self.report["added"])

    def test_a_changed_card(self):
        graph, report = extend(self.graph, export(cases.changed_catalog()), T1, FAR)
        # Safety names the quorum as an assumption, so it changes too.
        self.assertEqual(report["revised"], [QUORUM, SAFETY])
        self.assertEqual(report["disputed"], [PROGRESS])
        self.assertEqual(self.current(QUORUM, graph).body["revision"], 2)
        self.assertEqual(self.current(QUORUM, graph, T0).body["revision"], 1)
        self.assertEqual(self.trace(PROGRESS, graph)["outcome"], "disputed")
        self.assertEqual(self.trace(PROGRESS, graph, T0), self.trace(PROGRESS, at=T0))
        again, _ = extend(graph, export(cases.changed_catalog()), T1, FAR)
        self.assertEqual(again, graph)

    def test_a_new_revision_does_not_lose_a_dispute(self):
        digest = self.current(QUORUM).digest
        doubt = {"target": digest, "state": "disputed", "reason_code": "ODD", "receipt": None}
        other = {"relation": "contradicts", "source": self.current(SAFETY).digest, "target": digest}
        for kind, body, reason in (
            ("status", doubt, "ODD"),
            ("status", doubt | {"state": "retracted"}, "ODD"),
            ("edge", other, "CLAIMS_CONTRADICTED"),
        ):
            graph = append(self.graph, kind, T0, body)
            graph, report = extend(graph, export(cases.changed_catalog()), T1, FAR)
            self.assertIn(QUORUM, report["disputed"])
            self.assertEqual(self.trace(QUORUM, graph)["outcome"], "disputed")
            self.assertIn(reason, [s["reason_code"] for s in bodies(graph, "status")])

    def test_a_new_revision_does_not_lose_a_failed_replication(self):
        first, attempt = evidence("first"), evidence("attempt", finding="negative")
        graph = append(self.graph, "evidence", T0, first)
        graph = append(graph, "evidence", T0, attempt)
        for relation, source, target in (
            ("supports", evidence_digest(first), self.current(QUORUM).digest),
            ("reproduces", evidence_digest(attempt), evidence_digest(first)),
        ):
            link = {"relation": relation, "source": source, "target": target}
            graph = append(graph, "edge", T0, link)
        _, report = extend(graph, export(cases.changed_catalog()), T1, FAR)
        self.assertIn(QUORUM, report["disputed"])

    def test_a_person_can_raise_the_nature_of_an_unchanged_claim(self):
        before = self.current(QUORUM)
        body = {**before.body, "nature": "observation", "revision": 2}
        graph = append(self.graph, "claim", T0, body | {"previous_revision": before.digest})
        same, _ = extend(graph, export(), T1, FAR)
        self.assertEqual(same, graph)
        longer, _ = extend(graph, export(), T1, "2028-01-01T00:00:00Z")
        self.assertEqual(self.current(QUORUM, longer).body["nature"], "observation")
        # Once the statement changes, that judgement no longer applies.
        graph, _ = extend(graph, export(cases.changed_catalog()), T1, FAR)
        self.assertEqual(self.current(QUORUM, graph).body["nature"], "hypothesis")

    def test_a_part_leaves_the_rest_alone(self):
        graph, report = extend(self.graph, export(None, "beacon"), T1, FAR)
        self.assertEqual((graph, report["disputed"]), (self.graph, []))

    def test_refusals(self):
        self.assertReason("SYSTEMS_CARD_UNKNOWN", export, None, "nothing")
        early = "2025-01-01T00:00:00Z"
        self.assertReason("CLAIMS_LOG_BROKEN", extend, self.graph, export(), early, FAR)
        self.assertReason("CLAIMS_REVISION_INVALID", extend, new_graph(), export(), T1, T0)
        self.assertReason("PROJECT_MISMATCH", extend, new_graph("other"), export(), T0, FAR)
        body = {**self.current(QUORUM).body, "subject": {"type": "protocol", "id": "other"}}
        taken = append(new_graph(), "claim", T0, body)
        self.assertReason("DUPLICATE_ID", extend, taken, export(), T1, FAR)


class Shipped(oc_testing.Case):
    def test_every_record_fits_one_graph(self):
        graph = new_graph()
        exports = [card_export(catalog(), "systems"), card_export(primitives(), "crypto")]
        exports += [dossier_export(dossier) for dossier in library().values()]
        for found in exports:
            graph, report = extend(graph, found, T0, FAR)
            self.assertEqual(len(report["added"]), len(found.drafts))
        log = ClaimLog(graph)
        reader = ClaimGraph(log, None, Terms(Permit(), POLICY))
        outcomes = {reader.trace(n.body["claim_id"], T0)["outcome"] for n in log.claims(T0)}
        self.assertEqual(outcomes, {"insufficient_evidence", "disputed"})

    def test_cli(self):
        root = self.tempdir()
        times = ("--at", T0, "--valid-until", FAR)
        for area, item in (("systems", "raft"), ("crypto", "snark"), ("formal", "casper-finality")):
            code, graph = oc_testing.run_cli(area, "graph", item, *times)
            self.assertEqual(code, 0)
            path = root / f"{area}.json"
            path.write_text(json.dumps(graph))
            code, report = oc_testing.run_cli(
                area, "graph", item, *times, "--onto", str(path), "--report"
            )
            self.assertEqual((code, report["added"], report["revised"]), (0, [], []))
            self.assertTrue(report["unchanged"])
