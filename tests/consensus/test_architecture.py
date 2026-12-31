from __future__ import annotations

import copy
from dataclasses import replace
from itertools import combinations

import oc_testing
from consensus import architecture_cases as examples
from consensus import traces
from oc.consensus.analyze import analyze
from oc.consensus.architecture import DATA, Architectures, architectures
from oc.consensus.committees import audit
from oc.consensus.intersections import Committee, Threshold, bounded_intersection
from oc.consensus.trace import Trace
from oc.core.canonical import digest_object, load_file
from oc.core.cli import NO_DECISION, OK, REFUSED
from oc.core.schema import validate
from oc.systems.catalog import catalog

FIXTURES = oc_testing.FIXTURES / "consensus" / "architecture"


class ArchitectureTests(oc_testing.Case):
    def test_scientific_reasoning_exercises(self):
        found = architectures()
        for case in load_file(FIXTURES / "architecture-exercises.json")["cases"]:
            with self.subTest(case=case["case_id"]):
                result = found.compare(case["left"], case["right"])
                value = result
                for field in case["path"]:
                    value = value[field]
                self.assertEqual(value, case["expected"])
                self.assertEqual(result["empirical_scalability"], "NOT_ESTABLISHED")
                self.assertEqual(result["liveness"], "NOT_ESTABLISHED")
                self.assertTrue(case["rationale"])

    def test_structural_costs_keep_scope_and_source(self):
        found = architectures()
        one = "hotstuff@podc2019"
        report = found.compare(one, one)
        self.assertEqual(report["cost_comparison"]["state"], "MATCHED_STRUCTURAL_SCOPE")
        self.assertEqual(len(report["cost_comparison"]["pairs"]), 2)
        for pair in report["cost_comparison"]["pairs"]:
            left, right = pair["left"], pair["right"]
            self.assertEqual(left, right)
            for record in left["evidence"]["sources"]:
                self.assertTrue(record["source"]["revision"].startswith("git:"))
                self.assertTrue(record["locator"]["span_digest"].startswith("sha256:"))
                self.assertEqual(record["role"], "SECONDARY")

    def test_architecture_layers_with_distinct_evidence(self):
        code, result = oc_testing.run_cli(
            "consensus", "architecture", "nakamoto-work@bitcoin-design-v1", "op-stack@spec-a372bef"
        )
        self.assertEqual(code, OK)
        self.assertEqual(result["left"]["topology"], "MONOLITHIC")
        self.assertEqual(result["right"]["topology"], "MODULAR")
        layers = result["right"]["layers"]
        self.assertEqual(set(layers), {"ordering", "data_availability", "settlement", "execution"})
        self.assertNotEqual(layers["settlement"]["sources"], layers["data_availability"]["sources"])
        self.assertEqual(layers["settlement"]["sources"][0]["role"], "PRIMARY")
        self.assertEqual(result["right"]["claims"]["interoperability"]["state"], "DOCUMENTED")

    def test_stale_citations_card_and_requested_edition_fail_closed(self):
        original = load_file(DATA / "architectures.json")
        modified = copy.deepcopy(original)
        modified["citations"][0]["source_revision"] = "fixture:stale"
        self.assertReason("EVIDENCE_STALE", Architectures, modified, catalog())
        modified = copy.deepcopy(original)
        card = next(row for row in modified["profiles"] if row["card_id"] == "pbft")
        card["card_version"] = 2
        self.assertReason("EVIDENCE_STALE", Architectures, modified, catalog())
        self.assertReason("EVIDENCE_STALE", architectures().get, "pbft@unpublished")
        self.assertReason("UNKNOWN_SOURCE", architectures().get, "unlisted@v1")


class CommitteeTests(oc_testing.Case):
    def test_cli_fixtures_and_replay(self):
        for name, exit_code, state in (
            ("weighted-handoff", OK, "OBSERVATIONS_CHECKED"),
            ("weighted-shortfall", NO_DECISION, "UNRESOLVED"),
            ("incomplete-handoff", NO_DECISION, "UNRESOLVED"),
            ("conflicting-decisions", REFUSED, "CONFLICT_OBSERVED"),
        ):
            with self.subTest(name=name):
                file = FIXTURES / (name + ".json")
                args = ("consensus", "committee-audit", str(file))
                code, report = oc_testing.run_cli(*args)
                self.assertEqual((exit_code, state), (code, report["state"]))
                self.assertEqual(report["finality"], "NOT_ESTABLISHED")
                self.assertEqual((code, report), oc_testing.run_cli(*args))
                src = load_file(file)
                for pos, event in enumerate(src["events"]):
                    row = report["timeline"][pos]
                    self.assertEqual(row["source_pointer"], f"/events/{pos}")
                    self.assertEqual(
                        row["digest"], digest_object("consensus.committee_event", event)
                    )

    def test_both_certificates_bind_one_transition_with_each_committee_weight(self):
        positive = audit(examples.handoff())
        self.assertEqual(positive["last_active_committee"], "new")
        row = positive["timeline"][-1]
        self.assertEqual(row["state"], "HANDOFF_OBSERVED")
        self.assertEqual(row["observed_overlap"]["signers"], [])
        self.assertIsNotNone(row["enumeration"]["fault_only_or_disjoint_witness"])
        majority_of_names = audit(examples.handoff(new_signers="bef"))
        self.assertEqual(majority_of_names["timeline"][1]["observed_weight"], 6)
        self.assertEqual(majority_of_names["timeline"][1]["state"], "QUORUM_NOT_OBSERVED")
        self.assertEqual(majority_of_names["last_active_committee"], "old")
        changed = examples.handoff()
        changed["committees"][1]["weights"] = {"b": 1, "c": 5, "e": 3, "f": 1}
        report = audit(changed)
        self.assertEqual(report["timeline"][-1]["state"], "CERTIFICATE_SCOPE_MISMATCH")
        self.assertEqual(report["last_active_epoch"], 0)

    def test_missing_old_certificate_and_future_decisions_cannot_activate(self):
        original = examples.handoff()
        original["events"] = original["events"][1:]
        report = audit(original)
        self.assertEqual(report["timeline"][-1]["state"], "MISSING_CERTIFICATES")
        future = examples.certificate("future", 1, "new", "ce", "DECISION", examples.RED, slot=2)
        stale = examples.certificate("stale", 0, "old", "ab", "DECISION", examples.BLUE, slot=2)
        report = audit(examples.handoff(before=(future,), after=(stale,)))
        self.assertEqual(report["timeline"][0]["state"], "EPOCH_OR_COMMITTEE_MISMATCH")
        self.assertEqual(report["timeline"][-1]["state"], "EPOCH_OR_COMMITTEE_MISMATCH")
        self.assertEqual(report["state"], "UNRESOLVED")
        self.assertEqual(report["conflicting_decisions"], [])

    def test_conflicting_membership_reports_are_preserved(self):
        document = examples.handoff()
        document["events"].append(
            document["events"][-1] | {"event_id": "another-handoff", "committee_id": "old"}
        )
        report = audit(document)
        self.assertEqual(report["state"], "CONFLICT_OBSERVED")
        self.assertEqual(report["timeline"][-1]["state"], "CONFLICTING_HANDOFF_REPORT")
        self.assertEqual(report["last_active_committee"], "new")

    def test_conflicting_decision_certificates_report_intersecting_weight(self):
        same = examples.certificate("same", 0, "old", "ab", "DECISION", examples.RED, slot=4)
        other = examples.certificate("other", 0, "old", "acd", "DECISION", examples.BLUE, slot=4)
        report = audit(examples.handoff(before=(same, other)))
        evidence = report["conflicting_decisions"][0]
        self.assertTrue(evidence["same_epoch"])
        self.assertEqual(evidence["overlap"]["signers"], ["a"])
        self.assertEqual(evidence["overlap"]["old_weight"], 4)
        self.assertFalse(evidence["overlap"]["possibly_all_faulty"])

    def test_repeated_outside_or_invalid_members(self):
        for signers in ("cce", "cez"):
            with self.subTest(signers=signers):
                report = audit(examples.handoff(new_signers=signers))
                self.assertEqual(report["timeline"][1]["state"], "INVALID_SIGNERS")
                self.assertEqual(report["state"], "UNRESOLVED")
        bad = examples.handoff()
        bad["committees"][0]["weights"] = {"invalid/identifier": 1}
        self.assertReason("SCHEMA_INVALID", audit, bad)
        bad = examples.handoff()
        bad["events"][1]["event_id"] = bad["events"][0]["event_id"]
        self.assertReason("DUPLICATE_ID", audit, bad)

    def test_fault_envelope_is_required_even_with_two_quorums(self):
        for bound in (4, None):
            with self.subTest(bound=bound):
                new = replace(examples.NEW, max_faulty_weight=bound)
                document = examples.handoff()
                document["committees"][1] = new.to_dict()
                from oc.consensus.committees import handoff_subject

                digest = handoff_subject(document["trace_id"], 0, examples.OLD, new)
                document["events"][0]["subject_digest"] = digest
                document["events"][1]["subject_digest"] = digest
                result = audit(document)
                self.assertEqual(result["timeline"][-1]["state"], "UNSUPPORTED_FAULT_ENVELOPE")
                self.assertEqual(result["last_active_epoch"], 0)

    def test_minimal_weighted_quorums_match_independent_exhaustion(self):
        old, new = examples.OLD, examples.NEW
        first = [
            set(subset)
            for n in range(1, 5)
            for subset in combinations(old.weights, n)
            if 3 * sum(old.weights[x] for x in subset) > 2 * old.total
        ]
        second = [
            set(subset)
            for n in range(1, 5)
            for subset in combinations(new.weights, n)
            if 3 * sum(new.weights[x] for x in subset) > 2 * new.total
        ]
        overlap = [a & b for a in first for b in second]
        result = bounded_intersection(old, new)
        self.assertEqual(result["min_common_members"], min(map(len, overlap)))
        self.assertEqual(
            result["min_old_overlap_weight"],
            min(sum(old.weights[n] for n in row) for row in overlap),
        )
        self.assertEqual(
            result["min_new_overlap_weight"],
            min(sum(new.weights[n] for n in row) for row in overlap),
        )
        self.assertFalse(bounded_intersection(old, old)["fault_only_or_disjoint_witness"])
        wide = Committee("wide", {f"node-{n}": 1 for n in range(10)}, Threshold.MAJORITY, 0)
        self.assertEqual(bounded_intersection(wide, wide)["state"], "NOT_ENUMERATED")

    def test_inclusive_and_strict_thresholds_are_distinct(self):
        committee = Committee(
            "inclusive", {"a": 4, "b": 2, "c": 3}, Threshold.AT_LEAST_TWO_THIRDS, 2
        )
        pair = frozenset({"a", "b"})
        self.assertTrue(committee.has_quorum(pair))
        self.assertFalse(replace(committee, threshold=Threshold.STRICT_TWO_THIRDS).has_quorum(pair))


class ReplayRegressions(oc_testing.Case):
    def replay(self, protocol, values, **model):
        document = traces.trace("regression", protocol, values, model=traces.FOUR | model)
        report = analyze(Trace.from_dict(document), catalog())
        validate(report, "v1/consensus/analysis.schema.json")
        return report

    def test_phase_zero_with_unrelated_justification_cannot_finalize(self):
        observations = [
            *traces.link("abc", 0, 1),
            *traces.link("abc", 0, 2, "different-branch"),
            *traces.link("abc", 1, 3, "other-child"),
        ]
        for sequence in (observations, [*traces.link("abc", 0, 1), *traces.link("abc", 1, 2)]):
            report = self.replay("ethereum-phase0", sequence)
            self.assertEqual(report["finality"]["state"], "UNRESOLVED")
            self.assertIn(
                "CONSENSUS_CHECKPOINT_CONTEXT_UNKNOWN", report["finality"]["reason_codes"]
            )
            self.assertTrue(report["finality"]["positions"])
            self.assertEqual(report["progress"]["state"], "NO_DECISION_OBSERVED")

    def test_incompatible_epoch_zero_anchors_leave_finality_unresolved(self):
        alternate = [row | {"source_value": "other-genesis"} for row in traces.link("abc", 0, 2)]
        report = self.replay(
            "casper-ffg",
            [*traces.link("abc", 0, 1), *traces.link("abc", 1, 2), *alternate],
        )
        self.assertEqual(report["finality"]["state"], "UNRESOLVED")
        self.assertIn("CONSENSUS_CHECKPOINT_ANCHOR_CONFLICT", report["finality"]["reason_codes"])

    def test_reported_weighted_quorum_uses_weight_within_one_round(self):
        report = self.replay(
            "tendermint",
            [
                *traces.cast("bcd", "green", 1),
                *traces.cast("a", "green", 2),
                traces.commit("a", 2, 1, "green"),
            ],
            initial_configuration=traces.members("abcd", a=6, b=1, c=1, d=1),
        )
        noted = report["timeline"][-1]["quorum"]["groups"][0]
        self.assertEqual(noted["present"], ["a"])
        self.assertEqual(noted["weight"], 6)
        self.assertFalse(noted["enough"])

    def test_unsupported_progress_timing_does_not_change_observed_commitment(self):
        report = self.replay("tendermint", traces.cast("abc", "green"), timing="ASYNCHRONOUS")
        self.assertEqual(report["finality"]["state"], "FINAL_UNDER_MODEL")
        self.assertEqual(report["progress"]["liveness"], "NOT_ESTABLISHED")
        self.assertIn("CONSENSUS_TIMING_UNSUPPORTED", report["progress"]["reason_codes"])
