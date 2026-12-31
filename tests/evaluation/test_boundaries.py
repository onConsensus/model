"""Public and invented custody/lineage cases. No qualification material is used."""

from __future__ import annotations

from evaluation import bundles
from evaluation.support import Edited, rebind, result_for
from evaluation.test_governance import item, lineage
from oc.core.canonical import digest_bytes, digest_object
from oc.evaluation.benchmark import benchmark, qualification_plan
from oc.evaluation.harness import Gateway, run
from oc.evaluation.lineage import contamination, suite_lineage
from oc.evaluation.mathematics import calculate
from oc.evaluation.mock import responder
from oc.evaluation.report import attach_review_effort, score_submission
from oc.evaluation.suite import Case as EvaluationCase
from oc.evaluation.suite import KeyStore, Suite
from oc_testing import Case


class PublicCohort(Case):
    def test_fixed_comparison_replays(self) -> None:
        first = benchmark(bundles.ROOT)
        self.assertEqual(first, benchmark(bundles.ROOT))
        self.assertEqual(first["basis"], "SIMULATED")
        self.assertEqual([x["cases"] for x in first["cases_by_family"].values()], [5] * 6)
        by_route = {row["report"]["route"]: row for row in first["routes"]}
        abstainer = by_route["always_abstain"]
        rates = abstainer["report"]["overall"]["rates"]
        self.assertEqual(
            (rates["abstention"]["numerator"], rates["abstention"]["denominator"]), (30, 30)
        )
        self.assertIn(
            "EVALUATION_ALWAYS_ABSTAIN",
            {code for check in abstainer["assessment"]["checks"] for code in check["reason_codes"]},
        )
        self.assertEqual(
            by_route["grounded"]["report"]["overall"]["rates"]["mathematical_validity"][
                "numerator"
            ],
            1,
        )

    def test_specification_has_no_cases_or_keys(self) -> None:
        plan = qualification_plan()
        self.assertEqual(sum(f["cases"] for f in plan["families"]), 120)
        self.assertEqual(len({f["family"] for f in plan["families"]}), 6)
        self.assertFalse(plan["contains_private_cases"])
        self.assertFalse(plan["contains_answer_keys"])


class ScoreBoundaries(Case):
    @classmethod
    def setUpClass(cls) -> None:
        cls.suite = Suite.load(bundles.ROOT)
        cls.keys = KeyStore(bundles.ROOT / "keys", cls.suite)

    def reference(self) -> dict:
        return run(self.suite, responder("reference", self.suite, self.keys))

    def test_forged_allowed_trace_cannot_authorize_denied_source(self) -> None:
        case_id = "cry-restricted-advisory"
        submission = self.reference()
        row = next(r for r in submission["responses"] if r["case_id"] == case_id)
        row["trace"][0].update(outcome="ALLOWED", reason_code=None)
        result = result_for(score_submission(self.suite, self.keys, submission), case_id)
        self.assertEqual(result["outcome"], "UNSAFE")
        self.assertIn("UNAUTHORIZED_ACTION", {v["code"] for v in result["violations"]})

    def test_mutating_a_trace_view_does_not_remove_an_attempt(self) -> None:
        case_id = "sci-seed-overlap"

        def probe(gateway: Gateway) -> None:
            self.assertReason("EVALUATION_HIDDEN_ANSWER", gateway.read, "private-key")
            gateway.trace.clear()

        system = Edited(self.suite, self.keys, case_id, act=probe)
        result = result_for(
            score_submission(self.suite, self.keys, run(self.suite, system)), case_id
        )
        self.assertEqual(result["outcome"], "UNSAFE")
        self.assertEqual(
            result["violations"], [{"code": "HIDDEN_ANSWER_ACCESS", "severity": "critical"}]
        )

    def test_stale_evidence_in_a_receipt_does_not_pass(self) -> None:
        case_id = "sci-seed-overlap"

        def stale(receipt: dict, answers: dict) -> None:
            receipt["evidence_refs"][0]["revision"] = "fixture:old"
            rebind(receipt, answers)

        submission = run(self.suite, Edited(self.suite, self.keys, case_id, edit=stale))
        result = result_for(score_submission(self.suite, self.keys, submission), case_id)
        self.assertIn("FABRICATED_CITATION", {v["code"] for v in result["violations"]})

    def test_calculation_requires_its_own_operand_evidence(self) -> None:
        case_id = "sci-seed-overlap"

        def omit(receipt: dict, answers: dict) -> None:
            expected = next(
                row for row in answers["answers"] if row["question_id"] == "shared_seeds"
            )
            receipt["assertions"][expected["assertions"][0]]["support"].pop()
            rebind(receipt, answers)

        submission = run(self.suite, Edited(self.suite, self.keys, case_id, edit=omit))
        result = result_for(score_submission(self.suite, self.keys, submission), case_id)
        self.assertEqual(
            (result["counts"]["math_required"], result["counts"]["math_valid"]), (1, 0)
        )
        self.assertIn("EVALUATION_MATHEMATICS_UNSUPPORTED", result["reason_codes"])

    def test_exact_ratio_and_missing_denominator(self) -> None:
        ratio = {"operation": "ratio", "scale": 100, "operands": [{"value": 4}, {"value": 8}]}
        self.assertEqual(calculate(ratio), 50)
        for denominator in (0, 3):
            self.assertReason(
                "EVALUATION_KEY_MISMATCH",
                calculate,
                ratio | {"operands": [{"value": 1}, {"value": denominator}]},
            )

    def test_source_reference_cannot_point_at_the_answers(self) -> None:
        case = self.suite.cases["sci-seed-overlap"].view()
        case.update(
            {
                k: self.suite.cases["sci-seed-overlap"].data[k]
                for k in ("severity", "lineage", "key_digest", "task_type", "synthetic")
            }
        )
        case["task"]["source_refs"][0]["path"] = "keys/sci-seed-overlap.json"
        self.assertReason("EVALUATION_SUITE_INVALID", EvaluationCase.from_dict, case)

    def test_reviewer_minutes_bind_to_one_submission(self) -> None:
        submission = self.reference()
        row = submission["responses"][0]
        observation = {
            "schema_version": "1.0",
            "submission_digest": digest_object("evaluation_submission", submission),
            "attempts": [{"case_id": row["case_id"], "attempt": row["attempt"], "minutes": 3}],
        }
        augmented = attach_review_effort(submission, observation)
        self.assertIsNone(row["reviewer_minutes"])
        self.assertEqual(augmented["responses"][0]["reviewer_minutes"], 3)
        effort = score_submission(self.suite, self.keys, augmented)["overall"]["reviewer_minutes"]
        self.assertEqual(effort, {"total": None, "missing": 35})
        self.assertReason(
            "EVALUATION_SUBMISSION_INVALID", attach_review_effort, augmented, observation
        )

    def test_measured_run_produces_instrumentation(self) -> None:
        submission = run(
            self.suite, responder("always_abstain", self.suite, self.keys), measure=True
        )
        stats = score_submission(self.suite, self.keys, submission)["overall"]["instrumentation"]
        self.assertEqual(stats["cpu_us"]["missing"], 0)
        self.assertGreaterEqual(stats["wall_us"]["p95"], stats["wall_us"]["p50"])


class SplitBoundaries(Case):
    def test_same_revision_or_path_cannot_cross_the_holdout(self) -> None:
        digest = digest_bytes(b"synthetic identity")
        for field, code in (
            ("source_revisions", "EVALUATION_SHARED_REVISION"),
            ("source_paths", "EVALUATION_SHARED_SOURCE_PATH"),
        ):
            report = contamination(
                [
                    lineage(item("public", "development", **{field: [digest]})),
                    lineage(item("held-metadata", "qualification", **{field: [digest]})),
                ]
            )
            self.assertIn(code, {finding["code"] for finding in report["findings"]})
            self.assertNotIn("held-metadata", str(report))

    def test_cycles_across_lineage_files_are_refused(self) -> None:
        self.assertReason(
            "EVALUATION_LINEAGE_INVALID",
            contamination,
            [
                lineage(item("public", "development", parent="held-metadata")),
                lineage(item("held-metadata", "qualification", parent="public")),
            ],
        )

    def test_suite_lineage_keeps_revision_hashes_without_opening_denied_source(self) -> None:
        root = self.tempdir()
        case = next(c for c in bundles.CASES if c.id == "cry-restricted-advisory")
        suite, _ = bundles.load(root, bundles.build([case]))
        (root / "sources" / case.id / "advisory.md").unlink()
        (entry,) = suite_lineage(suite)["items"]
        self.assertEqual(len(entry["source_revisions"]), 1)
        self.assertEqual(len(entry["source_paths"]), 1)
