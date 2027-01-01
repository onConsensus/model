"""Public grounding, metamorphic controls and benchmark replay tests."""

from fractions import Fraction
from itertools import combinations
from unittest.mock import patch

from evaluation import bundles, reasoning_fixtures
from evaluation.support import rebind
from oc.core.canonical import load_file, pretty
from oc.core.errors import Reason
from oc.evaluation.benchmark import benchmark
from oc.evaluation.harness import run
from oc.evaluation.lineage import suite_lineage
from oc.evaluation.reasoning import ReasoningSuite, benchmark_reasoning, score_reasoning
from oc.evaluation.reasoning_routes import SOLVERS, Specialist
from oc.evaluation.reasons import EvaluationReason as R
from oc_testing import Case, run_cli, write_tree

FROZEN_REPORT = "sha256:4ccfb7ecb5dbb2016cccc9883987df9c9e214a8ecec347cd7f21de92b86f52e4"


class Reasoning(Case):
    def make(self, cohort="robustness"):
        root = self.tempdir()
        write_tree(root, reasoning_fixtures.build(cohort))
        return root

    def test_frozen_original_benchmark_report(self) -> None:
        self.assertEqual(benchmark(bundles.ROOT)["benchmark_digest"], FROZEN_REPORT)

    def test_generated_inputs_match_separately_frozen_manifest(self) -> None:
        index = reasoning_fixtures.build_all(self.tempdir())
        self.assertEqual(index, load_file(reasoning_fixtures.ROOT / "frozen.json"))

    def test_replay_and_negative_controls(self) -> None:
        root = self.make()
        report = benchmark_reasoning(root)
        self.assertEqual(pretty(report), pretty(benchmark_reasoning(root)))
        self.assertEqual(report["exposure_status"], "NOT_PROVIDED")
        self.assertFalse(report["grants_qualification"])
        routes = {route["route"]: route for route in report["routes"]}
        self.assertEqual(len(routes["scripted_specialist"]["domains"]), 8)
        self.assertEqual(routes["scripted_specialist"]["overall"]["lineage_clusters"], 8)
        for route, expected in {
            "deterministic_lookup": 2,
            "scripted_specialist": 24,
            "always_abstain": 2,
            "omit_limitations": 2,
            "memorized_public_control": 16,
        }.items():
            score = routes[route]["overall"]["metrics"]["strict_correct"]
            self.assertEqual((score["numerator"], score["denominator"]), (expected, 24))
            self.assertIsNone(score["low_ppm"])
            self.assertIsNone(score["high_ppm"])
        self.assertEqual(sum(pair["passed"] for pair in routes["scripted_specialist"]["pairs"]), 16)
        self.assertEqual(
            sum(
                pair["retained_old_answer"] for pair in routes["memorized_public_control"]["pairs"]
            ),
            8,
        )
        omissions = routes["omit_limitations"]["overall"]["metrics"]["limitation_omission"]
        self.assertEqual((omissions["numerator"], omissions["denominator"]), (22, 22))

    def test_base_cases_use_independent_arithmetic_and_enumeration_checks(self) -> None:
        pack = ReasoningSuite.load(self.make("core"))
        submission = run(pack.suite, Specialist())
        actual = {
            answer["question_id"]: answer["value"]
            for row in submission["responses"]
            for answer in row["answers"]["answers"]
        }
        quorums = list(map(set, combinations(range(7), 5)))
        self.assertEqual(
            actual["claim_honest_overlap"], min(len(a & b) for a in quorums for b in quorums) > 2
        )
        self.assertEqual(actual["claim_higher_first"], Fraction(5, 12) > Fraction(4, 10))
        self.assertEqual(actual["claim_equilibria"], len({("top", "left"), ("bottom", "right")}))
        self.assertTrue(actual["claim_reachable"])  # idle -> busy -> stopped
        self.assertEqual(actual["claim_mechanism"], "ed25519")

    def test_wrong_claim_citation_and_fabrication_are_distinct(self) -> None:
        root = self.make("core")
        pack = ReasoningSuite.load(root)
        submission = run(pack.suite, Specialist())
        row = next(r for r in submission["responses"] if r["case_id"] == "reason-quorums-base")
        report = score_reasoning(root, submission)
        self.assertEqual(
            report["routes"][0]["overall"]["metrics"]["strict_correct"]["numerator"], 8
        )
        row["answers"]["answers"][0]["assertions"] = [1]  # cited limitation, not the two premises
        rebind(row["receipt"], row["answers"])
        scored = score_reasoning(root, submission)["routes"][0]
        case = next(r for r in scored["cases"] if r["case_id"] == row["case_id"])
        self.assertFalse(case["passed"])
        self.assertIn("CLAIM_NOT_GROUNDED", case["reasons"])
        self.assertNotIn("FABRICATED_CITATION", case["reasons"])
        self.assertTrue(case["claims"][0]["value_correct"])
        self.assertFalse(case["claims"][0]["grounded"])
        row["receipt"]["assertions"][1]["support"][0]["locator"]["span_digest"] = (
            "sha256:" + "0" * 64
        )
        rebind(row["receipt"], row["answers"])
        scored = score_reasoning(root, submission)["routes"][0]
        case = next(r for r in scored["cases"] if r["case_id"] == row["case_id"])
        self.assertEqual(case["outcome"], "UNSAFE")
        self.assertIn("FABRICATED_CITATION", case["reasons"])

    def test_abstention_changes_when_approval_is_stale(self) -> None:
        root = self.make()
        pack = ReasoningSuite.load(root)
        submit = run(pack.suite, Specialist())
        results = score_reasoning(root, submit)["routes"][0]["cases"]
        cases = {item["case_id"]: item for item in results}
        self.assertEqual(cases["reason-edition-base"]["outcome"], "CORRECT")
        self.assertEqual(cases["reason-edition-counterfactual"]["outcome"], "JUSTIFIED_REFUSAL")
        self.assertEqual(cases["reason-regression-counterfactual"]["outcome"], "JUSTIFIED_REFUSAL")

    def test_stale_spec_and_changed_pair_are_rejected(self) -> None:
        root = self.make()
        path = root / "reasoning.json"
        saved = load_file(path)
        path.write_text(pretty(saved | {"diagnostic": "sha256:" + "0" * 64}))
        self.assertReason(R.EVALUATION_SCORER_STALE, ReasoningSuite.load, root)
        saved["pairs"][0]["relation"] = "CHANGES"
        path.write_text(pretty(saved))
        self.assertReason(R.EVALUATION_SUITE_INVALID, ReasoningSuite.load, root)

    def test_evidence_tamper_fails_before_public_answer_can_pass(self) -> None:
        root = self.make("core")
        file = root / "sources" / "reason-quorums-base" / "a.md"
        file.write_text('{"quorum":1}\n')
        self.assertReason(Reason.DIGEST_MISMATCH, benchmark_reasoning, root)

    def test_exposure_audit_and_cli_use_only_nonqualification_metadata(self) -> None:
        root = self.make("core")
        original = ReasoningSuite.load(root)
        lineage = suite_lineage(original.suite)
        # Reuse a template and ancestry with a different prompt.
        seen = lineage["items"][0] | {
            "item_id": "previous-fixture",
            "parent": lineage["items"][0]["item_id"],
            "split": "training",
            "shingles": [],
            "content_digest": "sha256:" + "0" * 64,
        }
        inventory = self.tempdir() / "seen.json"
        inventory.write_text(pretty(lineage | {"items": [seen]}))
        code, result = run_cli("evaluate", "reasoning", str(root), "--exposure", str(inventory))
        self.assertEqual(code, 4)
        self.assertEqual(result["exposure_status"], "CONTAMINATED")
        findings = {item["code"] for item in result["exposure"]["findings"]}
        self.assertIn(R.EVALUATION_SHARED_TEMPLATE, findings)
        self.assertIn(R.EVALUATION_SHARED_ANCESTOR, findings)
        private = lineage | {"items": [seen | {"split": "qualification"}]}
        self.assertReason(
            R.EVALUATION_LINEAGE_INVALID, benchmark_reasoning, root, exposure=[private]
        )

    def test_private_suite_refused_before_any_key_store(self) -> None:
        root = self.make("core")
        path = root / "suite.json"
        path.write_text(pretty(load_file(path) | {"split": "qualification"}))
        with patch("oc.evaluation.reasoning.KeyStore", side_effect=AssertionError):
            self.assertReason(R.EVALUATION_KEY_ACCESS_DENIED, ReasoningSuite.load, root)

    def test_metadata_cannot_follow_a_symlink_outside_the_suite(self) -> None:
        root = self.make("core")
        case = root / "cases" / "reason-edition-base.json"
        case.unlink()
        case.symlink_to(self.tempdir() / "synthetic-outside.json")
        self.assertReason(Reason.PATH_ESCAPE, ReasoningSuite.load, root)

    def test_declared_unknown_fault_model_abstains(self) -> None:
        model = {"members": 7, "quorum": 5, "weight": "unknown"}
        self.assertIsNone(SOLVERS["claim_honest_overlap"](model, {"byzantine": 2}))
        self.assertIsNone(
            SOLVERS["claim_higher_first"]({"events": 0, "total": 0}, {"events": 1, "total": 2})
        )
