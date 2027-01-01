from __future__ import annotations

import copy
from fractions import Fraction
from statistics import analyses
from statistics import synthetic_cases as samples
from unittest import mock

import oc_testing
from oc.core.canonical import digest_object, pretty
from oc.core.cli import NO_DECISION, OK, REFUSED
from oc.statistics.analysis import assess, family_report
from oc.statistics.cli import REFERENCES
from oc.statistics.synthetic import report


def evaluate(action, case):
    return report(action, case, REFERENCES[action])


def codes(result):
    return {finding["code"] for finding in result["findings"] if finding["code"] is not None}


class Reference(oc_testing.Case):
    def test_binomial_distribution_and_prospective_power(self):
        result = evaluate("binomial", samples.binomial())["results"]
        self.assertEqual(result["rejection_at_or_above"], 4)
        self.assertEqual(
            (result["null_sampling_mean"], result["null_sampling_variance"]), ("2", "1")
        )
        self.assertEqual((result["size_exact"], result["power_exact"]), ("1/16", "81/256"))
        self.assertEqual(result["trials_for_worst_case_precision"], "21")
        self.assertFalse(result["power_target_met"])
        self.assertFalse(result["precision_target_met"])
        for n in range(1, 9):
            case = samples.binomial() | {"trials": n}
            result = evaluate("binomial", case)["results"]
            self.assertLessEqual(Fraction(result["size_exact"]), Fraction(1, 10))
            if result["rejection_at_or_above"] is None:
                self.assertEqual(result["power_exact"], "0")

    def test_beta_posterior_and_prior_only(self):
        case = samples.bayes()
        result = evaluate("bayes", case)["results"]
        self.assertEqual((result["posterior_alpha"], result["posterior_beta"]), (2, 1))
        self.assertEqual(result["mean_exact"], "2/3")
        self.assertEqual(result["variance_exact"], "1/18")
        self.assertEqual(result["exceeds_exact"], "3/4")
        self.assertEqual(
            result["equal_tailed_credible_interval"], {"low": "0.158114", "high": "0.987421"}
        )
        self.assertTrue(
            evaluate("bayes", case | {"trials": 0, "successes": 0})["results"]["prior_only"]
        )
        self.assertReason(
            "STATISTICS_DENOMINATOR_MISMATCH", evaluate, "bayes", case | {"trials": 0}
        )
        for threshold, p in (("0", "1"), ("1", "0")):
            self.assertEqual(
                evaluate("bayes", case | {"exceeds": threshold})["results"]["exceeds_exact"], p
            )

    def test_independent_effect_sizes_and_boundary(self):
        case = samples.effect()
        result = evaluate("effect", case)["results"]
        for field, expected in (
            ("risk_difference_exact", "1/5"),
            ("risk_ratio_exact", "4/3"),
            ("odds_ratio_exact", "8/3"),
        ):
            self.assertEqual(result[field], expected)
        self.assertEqual(
            result["risk_difference_newcombe_interval"], {"low": "0.052431", "high": "0.333873"}
        )
        case["baseline"]["events"] = 0
        result = evaluate("effect", case)["results"]
        self.assertIsNone(result["risk_ratio_exact"])
        self.assertIsNone(result["odds_ratio_exact"])
        self.assertEqual(result["risk_difference_exact"], "4/5")

    def test_nonresponse_sensitivity_preserves_inconclusive_and_negative_ranges(self):
        case = samples.sensitivity()
        result = evaluate("sensitivity", case)["results"]
        self.assertEqual(result["observed_difference_exact"], "2/5")
        self.assertEqual(result["adjusted_difference_low_exact"], "-3/10")
        self.assertEqual(result["adjusted_difference_high_exact"], "7/10")
        self.assertEqual(result["threshold_position"], "UNRESOLVED")
        self.assertEqual(
            evaluate("sensitivity", case | {"threshold": "0.8"})["results"]["threshold_position"],
            "BELOW",
        )
        case["comparison"]["delta_high"] = "-0.8"
        self.assertReason("STATISTICS_BOUNDS_INVALID", evaluate, "sensitivity", case)

    def test_random_and_common_effects_have_different_uncertainty(self):
        case = samples.meta()
        result = evaluate("meta", case)["results"]
        self.assertEqual(result["estimate_exact"], "1")
        self.assertEqual(result["q_exact"], "8")
        self.assertEqual(result["i_squared_exact"], "7/8")
        self.assertEqual(result["tau_squared_dl_exact"], "7/4")
        self.assertEqual(result["model_variance_exact"], "1")
        common = evaluate("meta", case | {"method": "common_effect"})["results"]
        self.assertEqual(common["model_variance_exact"], "1/8")
        case["assumptions"]["independent"] = "unknown"
        blocked = evaluate("meta", case)
        self.assertEqual(blocked["verdict"], "UNKNOWN")
        self.assertNotIn("estimate_exact", blocked["results"])
        case["studies"][1]["study_id"] = case["studies"][0]["study_id"]
        self.assertReason("STATISTICS_DATA_INVALID", evaluate, "meta", case)

    def test_graph_backdoor_and_unsupported_assumptions(self):
        case = samples.identify()
        self.assertEqual(
            evaluate("identify", case)["results"]["identification"], "IDENTIFIED_UNDER_ASSUMPTIONS"
        )
        bad = evaluate("identify", case | {"adjust": []})
        self.assertEqual(bad["verdict"], "FAIL")
        self.assertEqual(
            bad["results"]["open_path_in_moralized_backdoor_graph"], ["treat", "cause", "result"]
        )
        case["assumptions"]["positivity"] = "unknown"
        self.assertEqual(evaluate("identify", case)["verdict"], "UNKNOWN")
        case["assumptions"]["selection"] = "present"
        self.assertIn("STATISTICS_SELECTION_BIAS", codes(evaluate("identify", case)))
        case["nodes"][2]["observed"] = False
        self.assertReason("STATISTICS_DATA_INVALID", evaluate, "identify", case)

    def test_collider_conditioning_and_descendants(self):
        case = samples.identify()
        case["nodes"] += [{"id": key, "observed": True} for key in ("fork", "post")]
        case["edges"] = [
            {"source": a, "target": b}
            for a, b in (
                ("cause", "treat"),
                ("cause", "fork"),
                ("post", "fork"),
                ("post", "result"),
                ("treat", "result"),
                ("treat", "child"),
            )
        ]
        case["nodes"].append({"id": "child", "observed": True})
        self.assertEqual(evaluate("identify", case | {"adjust": []})["verdict"], "PASS")
        self.assertIn(
            "STATISTICS_CONFOUNDED", codes(evaluate("identify", case | {"adjust": ["fork"]}))
        )
        blocked = evaluate("identify", case | {"adjust": ["child"]})
        self.assertEqual(blocked["results"]["post_treatment_adjustment"], ["child"])
        case["edges"].append({"source": "result", "target": "cause"})
        self.assertReason("STATISTICS_DATA_INVALID", evaluate, "identify", case)

    def test_fixture_byte_replay_and_refusal(self):
        for name, case in samples.fixture_cases().items():
            with self.subTest(case=name):
                fixture = samples.FIXTURES / f"{name}.json"
                self.assertEqual(fixture.read_text(encoding="utf-8"), pretty(case))
                action = "identify" if name == "unadjusted" else name
                args = ("statistics", action, str(fixture))
                expected = REFUSED if name == "unadjusted" else OK
                outcome, body = oc_testing.run_cli(*args)
                self.assertEqual(outcome, expected)
                self.assertEqual((outcome, body), oc_testing.run_cli(*args))
                self.assertEqual(body, evaluate(action, case))
        self.assertReason("SCHEMA_INVALID", evaluate, "meta", samples.meta() | {"synthetic": False})

    def test_abstention_exit_code(self):
        case = samples.identify()
        case["assumptions"]["graph_adequacy"] = "unknown"
        with mock.patch("oc.statistics.cli.load_file", return_value=case):
            outcome, _ = oc_testing.run_cli("statistics", "identify", "fixture")
        self.assertEqual(outcome, NO_DECISION)


class Methodology(oc_testing.Case):
    def test_observed_run_cli_replays_and_refuses_outcome_stopping(self):
        folder = analyses.FIXTURE / "execution"
        args = (
            "statistics",
            "assess",
            str(folder / "analysis.json"),
            "--plan",
            str(folder / "plan.json"),
            "--registrations",
            str(folder / "history.json"),
            "--execution",
        )
        good = (*args, str(folder / "record.json"))
        code, found = oc_testing.run_cli(*good)
        self.assertEqual((code, found["outcome"]), (OK, "SUPPORTED"))
        self.assertEqual((code, found), oc_testing.run_cli(*good))
        code, found = oc_testing.run_cli(*args, str(folder / "outcome-stop.json"))
        self.assertEqual((code, found["outcome"]), (REFUSED, "NOT_EVALUABLE"))
        self.assertIn("STATISTICS_STOPPING_UNVERIFIED", codes(found))

    def test_rule_scope_audit_and_observed_stopping(self):
        request, plan, history, run = analyses.recorded_execution()
        records = history["records"]
        answer = assess(request, plan=plan, registrations=records, execution=run)
        self.assertEqual(answer["outcome"], "SUPPORTED")
        self.assertEqual(answer["execution_digest"], digest_object("statistics.execution", run))
        self.assertEqual(assess(request, plan=plan, registrations=records)["verdict"], "UNKNOWN")
        for field, value, reason in (
            ("interim_looks", 1, "STATISTICS_STOPPING_UNVERIFIED"),
            ("stopped_by", "outcome", "STATISTICS_STOPPING_UNVERIFIED"),
            ("stopped_by", "external", "STATISTICS_STOPPING_UNVERIFIED"),
            ("analysis_digest", "sha256:" + "0" * 64, "STATISTICS_PLAN_MISMATCH"),
            ("observed_at", "2026-01-09T00:00:00Z", "STATISTICS_PLAN_MISMATCH"),
        ):
            found = assess(
                request, plan=plan, registrations=records, execution=run | {field: value}
            )
            self.assertEqual(found["outcome"], "NOT_EVALUABLE")
            self.assertIn(reason, codes(found))
        old_frame = copy.deepcopy(request)
        old_frame["observed"]["frame"] = "other population"
        found = assess(old_frame, plan=plan, registrations=records)
        self.assertIn("STATISTICS_PLAN_MISMATCH", codes(found))

    def test_precision_is_required_for_registered_decision(self):
        request, plan, history, run = analyses.recorded_execution(target="0.01")
        found = assess(request, plan=plan, registrations=history["records"], execution=run)
        self.assertEqual(found["outcome"], "INCONCLUSIVE")
        self.assertIn("STATISTICS_PRECISION_MISSED", codes(found))
        self.assertIsNotNone(found["estimate"])

    def test_no_response_blocks_paired_significance_and_complete_enumeration(self):
        request = analyses.paired() | {"target_half_width": None}
        request["accounting"] |= {"planned": 1050, "no_response": 1000}
        answer = assess(request)
        self.assertIsNone(answer["uncertainty"]["p_value"])
        self.assertEqual(answer["outcome"], "INCONCLUSIVE")
        self.assertIn("STATISTICS_MISSING_DECIDES", codes(answer))
        request = analyses.enumerated()
        request["accounting"] |= {"planned": 6, "missing": 1}
        answer = assess(request)
        self.assertEqual(answer["outcome"], "INCONCLUSIVE")
        self.assertIn("STATISTICS_ENUMERATION_INCOMPLETE", codes(answer))

    def test_repeated_and_paired_structures_have_different_requirements(self):
        request = analyses.simulated()
        request["data"]["dependence"] = "repeated"
        self.assertIn("STATISTICS_DEPENDENCE_IGNORED", codes(assess(request)))
        request["unit_of_analysis"]["clustered_by"] = "block"
        self.assertEqual(assess(request)["estimate"]["independent_units"], 5)
        request = analyses.paired()
        request["data"]["dependence"] = "independent"
        self.assertIn("STATISTICS_DEPENDENCE_IGNORED", codes(assess(request)))

    def test_family_rejects_unadjusted_claim_and_missing_p_value(self):
        request = analyses.family()
        for test in request["tests"]:
            test["claimed_significant"] = False
        request["tests"][0] = {"name": "missing", "p_value": None, "claimed_significant": True}
        request["tests"][1] = {"name": "border", "p_value": "0.04", "claimed_significant": True}
        for test in request["tests"][2:]:
            test["p_value"] = "1"
        found = family_report(request)
        self.assertEqual(found["verdict"], "FAIL")
        self.assertEqual(
            {
                f["subject"]
                for f in found["findings"]
                if f["code"] == "STATISTICS_SIGNIFICANCE_UNSUPPORTED"
            },
            {"missing", "border"},
        )
        self.assertTrue(all(not line["below_alpha"] for line in found["tests"]))
        self.assertIsNotNone(found["tests"][1]["adjusted"])
