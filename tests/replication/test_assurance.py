"""Adversarial and longitudinal checks over synthetic replication evidence."""

from __future__ import annotations

import copy
import json
from typing import Any

from oc.core.canonical import digest_object
from oc.replication.compare import compare, record_digest
from oc.replication.history import history, standing
from oc_testing import Case, run_cli, write_tree
from replication import attempts
from replication.assurance_cases import FIXTURE, Bundle, expected, registry


def codes(document: dict[str, Any]) -> set[str]:
    return {f["code"] for f in document["findings"] if f["code"] is not None}


class ReceiptAssurance(Case):
    def test_recorded_output_in_a_different_slot_does_not_count_as_fresh(self) -> None:
        pair = attempts.pair()
        for change in (
            {"data": pair.attempt["data"] | {"output_digest": pair.source["result_digest"]}},
            {"result_digest": pair.source["data"]["output_digest"]},
        ):
            item = attempts.pair()
            item.attempt.update(change)
            report = item.seal().report()
            self.assertEqual((report["outcome"], report["verdict"]), ("NOT_EVALUABLE", "UNKNOWN"))
            self.assertIn("REPLICATION_RESULT_IDENTICAL", codes(report))
        item = attempts.pair()
        item.attempt["evidence"].append(item.source["data"]["output_digest"])
        self.assertIn("REPLICATION_EVIDENCE_REUSED", codes(item.seal().report()))
        self.assertEqual(attempts.pair("INDEPENDENT_RECOUNT").report()["verdict"], "PASS")

    def test_cutoff_conflicting_receipts_and_unusable_approvals(self) -> None:
        item = attempts.pair()
        first = item.report()
        found = history(item.source, [first], as_of="2026-02-02T00:00:00Z")
        self.assertEqual(found["entries"], [])
        self.assertIn("REPLICATION_REPORT_FUTURE", codes(found))
        item.attempt["metrics"][0]["value"] = "-1.41"
        second = item.seal().report()
        found = history(
            item.source, [second, first], as_of=attempts.AS_OF, registry=registry(first)
        )
        self.assertEqual(found["counts"], {"INVALID": 2})
        self.assertIn("REPLICATION_ATTEMPT_CONFLICT", codes(found))
        self.assertEqual(
            found,
            history(item.source, [first, second], as_of=attempts.AS_OF, registry=registry(first)),
        )
        item.attempt["environment"]["controller"] = "synthetic-independent-host"
        amended = item.seal().report()
        for modification in (
            {"identity_ref": "synthetic-independent-host"},
            {"subject_digest": first["report_digest"]},
            {"decided_at": item.attempt["completed_at"]},
            {"expires": attempts.AS_OF},
        ):
            decision = registry(amended, **modification)
            self.assertEqual(
                standing(amended, decision, attempts.AS_OF)[0], "AWAITING_CONFIRMATION"
            )
        self.assertEqual(
            standing(amended, registry(amended), attempts.AS_OF)[0], "CONFIRMED_REPLICATION"
        )

    def test_separate_run_names_cannot_lift_shared_raw_output(self) -> None:
        first, second = attempts.pair(), attempts.pair(name="replication-second-receipt")
        second.attempt["data"]["output_digest"] = first.attempt["data"]["output_digest"]
        admitted, repeated = first.report(), second.seal().report()
        found = history(
            first.source, [admitted, repeated], as_of=attempts.AS_OF, registry=registry(admitted)
        )
        self.assertEqual(found["verdict"], "UNKNOWN")
        self.assertIn("REPLICATION_OUTPUT_REUSED_ACROSS_RUNS", codes(found))
        self.assertEqual(found["counts"], {"AWAITING_CONFIRMATION": 2})
        recount = attempts.pair("INDEPENDENT_RECOUNT")
        recount.attempt["environment"]["controller"] = attempts.AUTHOR
        self.assertEqual(recount.seal().report()["label"], "ALTERNATIVE_IMPLEMENTATION")

    def test_failed_or_rewritten_comparison_cannot_be_confirmed(self) -> None:
        item = attempts.pair()
        item.attempt["ci_conclusion"] = "cancelled"
        report = item.seal().report()
        self.assertIn("REPLICATION_INCOMPLETE", codes(report))
        self.assertEqual(report["outcome"], "INCOMPLETE")
        body = {key: value for key, value in report.items() if key != "report_digest"}
        body["outcome"] = "AGREES"
        forged = body | {"report_digest": record_digest("report", body)}
        self.assertReason(
            "REPLICATION_REPORT_ALTERED", history, item.source, [forged], as_of=attempts.AS_OF
        )
        item = attempts.pair()
        item.request["frozen_at"] = "2026-01-09T00:00:00Z"
        self.assertIn("REPLICATION_TIME_INVALID", codes(item.seal().report()))


class ClaimAssessment(Case):
    def test_recorded_statistics_ledger_and_edition_form_an_inconclusive_matrix(self) -> None:
        bundle = Bundle()
        report = bundle.assess()
        self.assertEqual((report["verdict"], report["interpretation"]), ("PASS", "INCONCLUSIVE"))
        self.assertEqual(report["report"]["outcome"], "AGREES")
        self.assertEqual(report["edition_trace_digest"], bundle.edition["trace_digest"])
        self.assertEqual(report["statistical_assessments"]["source"]["outcome"], "INCONCLUSIVE")
        self.assertEqual(
            report["claim"]["source_links"][0]["evidence_digest"], bundle.graph.digests["original"]
        )
        self.assertEqual(report["case_matrix"]["attempt"]["completed"], 8)
        self.assertTrue(report["report"]["assurance"]["provenance_complete"])
        self.assertEqual(report["report"]["assurance"]["differences"][-1]["state"], "CHANGED")
        self.assertIn("REPLICATION_SCIENTIFIC_INCONCLUSIVE", codes(report))
        self.assertEqual(report, bundle.assess())

    def test_common_runtime_audited_but_shared_oracle_blocks_independence(self) -> None:
        bundle = Bundle()
        seen = bundle.assess()["report"]["assurance"]["shared_dependencies"]
        self.assertFalse(seen[0]["compromises_independence"])
        digest = attempts.digest("synthetic common oracle")
        bundle.pair.source["provenance"]["dependencies"].append(
            {"kind": "oracle", "digest": digest}
        )
        bundle.pair.attempt["provenance"]["dependencies"].append(
            {"kind": "library", "digest": digest}
        )
        bundle.freeze()
        checked = bundle.assess()
        self.assertEqual(checked["report"]["label"], "FRESH_REPEAT")
        self.assertEqual(checked["interpretation"], "NO_DECISION")
        self.assertIn("REPLICATION_SHARED_DEPENDENCY", codes(checked))
        self.assertIn("shared_dependencies", {row["category"] for row in checked["taxonomy"]})

    def test_frozen_protocol_catches_resealed_tolerances_and_revision_drift(self) -> None:
        bundle = Bundle()
        bundle.pair.request["tolerances"] = copy.deepcopy(bundle.pair.request["tolerances"])
        bundle.pair.request["tolerances"][0]["limit"] = "999"
        bundle.pair.seal()
        report = bundle.assess()
        self.assertIn("REPLICATION_PROTOCOL_CHANGED", codes(report))
        self.assertIsNotNone(report["report"]["metrics"][0]["delta"])
        self.assertIsNone(report["report"]["metrics"][0]["within"])
        self.assertNotIn("REPLICATION_REQUEST_CHANGED", codes(report))
        item = bundle.pair
        missing = compare(item.source, item.request, item.attempt, item.authorization)
        self.assertIn("REPLICATION_PROTOCOL_MISSING", codes(missing))
        bundle = Bundle()
        bundle.pair.attempt["provenance"]["implementation_revision"] = "fixture:unplanned-program"
        bundle.pair.seal()
        self.assertIn("REPLICATION_PROTOCOL_CHANGED", codes(bundle.assess()))

    def test_scoped_agreement_and_disagreement_do_not_mutate_claim_or_edition(self) -> None:
        bundle = Bundle()
        for receipt in (bundle.pair.source, bundle.pair.attempt):
            receipt["conclusion"] = "SUPPORTED"
        bundle.freeze()
        assert bundle.pair.authorization is not None
        first = bundle.assess(assessments=None)
        self.assertEqual(first["interpretation"], "CONCORDANT_PENDING_REVIEW")
        decision = registry(first["report"])
        self.assertEqual(
            bundle.assess(assessments=None, registry=decision)["interpretation"],
            "CONCORDANT_REVIEW_RECORDED",
        )
        bundle.pair.attempt["conclusion"] = "REFUTED"
        bundle.pair.seal()
        report = bundle.assess(assessments=None, registry=decision)
        self.assertEqual((report["interpretation"], report["confirmations"]), ("DISPUTED", []))
        self.assertIn("REPLICATION_SCIENTIFIC_DISAGREEMENT", codes(report))
        self.assertEqual(report["claim"]["attempt_links"], [])
        self.assertEqual(bundle.edition["state"], "released")
        bundle.graph.status(bundle.protocol["claim_id"], "disputed", at="2026-02-15T00:00:00Z")
        report = bundle.assess(assessments=None)
        self.assertEqual(report["interpretation"], "NO_DECISION")
        self.assertIn("REPLICATION_CLAIM_ALERT", codes(report))

    def test_incomplete_or_stale_context_cannot_elevate_a_report(self) -> None:
        bundle = Bundle()
        incomplete = bundle.assess(ledger=None)
        self.assertEqual(
            (incomplete["verdict"], incomplete["interpretation"]), ("UNKNOWN", "NO_DECISION")
        )
        changed = copy.deepcopy(bundle.edition)
        changed["state"] = "withdrawn"
        body = {k: v for k, v in changed.items() if k != "trace_digest"}
        changed["trace_digest"] = digest_object("editions.trace", body)
        self.assertIn("REPLICATION_CONTEXT_STALE", codes(bundle.assess(edition=changed)))
        changed = copy.deepcopy(bundle.ledger)
        changed["study"] = "synthetic-unrelated"
        body = {k: v for k, v in changed.items() if k != "ledger_digest"}
        changed["ledger_digest"] = digest_object("design.case_ledger", body)
        self.assertIn("REPLICATION_CONTEXT_MISMATCH", codes(bundle.assess(ledger=changed)))
        bundle.pair.attempt["cases"].update(completed=7, missing=["t8"])
        bundle.pair.attempt["state"] = "PARTIAL"
        report = bundle.assess()
        self.assertEqual(report["report"]["outcome"], "INCOMPLETE")
        self.assertEqual(report["case_matrix"]["attempt"]["missing"], ["t8"])
        self.assertEqual(report["interpretation"], "NO_DECISION")

    def test_fixture_and_cli_are_deterministic(self) -> None:
        bundle = Bundle()
        self.assertEqual(json.loads(FIXTURE.read_bytes()), expected(bundle))
        root = self.tempdir()
        write_tree(root, bundle.files())
        argv = (
            "replication",
            "assess",
            str(root / "source.json"),
            str(root / "request.json"),
            str(root / "attempt.json"),
            "--authorization",
            str(root / "authorization.json"),
            "--protocol",
            str(root / "protocol.json"),
            "--ledger",
            str(root / "ledger.json"),
            "--edition",
            str(root / "edition.json"),
            "--claim-graph",
            str(root / "claim-graph.json"),
            "--assessments",
            str(root / "assessments.json"),
            "--as-of",
            attempts.AS_OF,
        )
        self.assertEqual(run_cli(*argv), (0, bundle.assess()))
