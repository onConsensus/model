"""What an analysis may say, and the outcome of its registered rule."""

from __future__ import annotations

from collections.abc import Callable
from statistics import analyses
from typing import Any

import oc_testing
from oc.statistics.analysis import assess, family_report
from oc.statistics.leakage import leakage
from oc.statistics.registration import rule_commitment, rule_specification

type Request = dict[str, Any]


def codes(report: dict[str, Any], required: bool = True) -> set[str]:
    return {i["code"] for i in report["findings"] if i["code"] and i["required"] is required}


class AssessmentTest(oc_testing.Case):
    def assertOutcome(self, request: Request, outcome: str, *advisory: str) -> dict[str, Any]:
        report = assess(request)
        self.assertEqual((report["verdict"], codes(report)), ("PASS", set()))
        self.assertEqual((report["outcome"], codes(report, False)), (outcome, set(advisory)))
        return report

    def assertRefused(self, request: Request, code: str, verdict: str = "FAIL") -> dict[str, Any]:
        report = assess(request)
        self.assertEqual((report["verdict"], codes(report)), (verdict, {code}))
        self.assertEqual(report["outcome"], "NOT_EVALUABLE")
        return report

    def assertWorstCase(self, report: dict[str, Any], low: str, high: str) -> None:
        self.assertEqual(report["missingness"]["worst_case"], {"low": low, "high": high})

    def test_supported(self) -> None:
        report = self.assertOutcome(analyses.base(), "SUPPORTED")
        estimate = report["estimate"]
        self.assertEqual((estimate["exact"], estimate["value"]), ("1/5", "0.200000"))
        self.assertEqual(report["uncertainty"]["interval"], {"low": "0.052431", "high": "0.333873"})
        self.assertEqual(report, assess(analyses.base()))

    def test_negative_and_undecided_outcomes_are_kept(self) -> None:
        reverse = analyses.base()
        reverse["data"]["arms"].reverse()
        report = self.assertOutcome(reverse, "REFUTED")
        self.assertEqual(report["estimate"]["value"], "-0.200000")
        null = analyses.base()
        null["data"]["arms"][1] |= {"events": 42}
        report = self.assertOutcome(null, "INCONCLUSIVE", "STATISTICS_PRECISION_MISSED")
        self.assertEqual(report["estimate"]["exact"], "0")
        self.assertIsNotNone(report["uncertainty"]["interval"])

    def test_three_kinds_of_uncertainty(self) -> None:
        counted = self.assertOutcome(analyses.enumerated(), "REFUTED")
        self.assertEqual(counted["estimate"]["exact"], "2/5")
        for member in ("interval", "p_value", "confidence", "half_width", "method"):
            self.assertIsNone(counted["uncertainty"][member], member)
        simulated = self.assertOutcome(analyses.simulated(), "SUPPORTED", "STATISTICS_FEW_CLUSTERS")
        self.assertEqual(simulated["uncertainty"]["source"], "monte_carlo")
        self.assertEqual(
            simulated["uncertainty"]["interval"], {"low": "1.036757", "high": "4.963243"}
        )
        self.assertEqual(assess(analyses.base())["uncertainty"]["source"], "sampling")

    def test_clustered_rows(self) -> None:
        report = self.assertOutcome(analyses.clustered(), "INCONCLUSIVE", "STATISTICS_FEW_CLUSTERS")
        self.assertEqual(report["estimate"]["independent_units"], 4)
        self.assertEqual(report["uncertainty"]["design_effect"], "6.666667")
        ignored = analyses.clustered()
        ignored["data"]["arms"][0]["clusters"] = None
        report = self.assertRefused(ignored, "STATISTICS_DEPENDENCE_IGNORED")
        self.assertIsNone(report["estimate"])
        two_arms = analyses.base()
        two_arms["unit_of_analysis"]["clustered_by"] = "site"
        self.assertRefused(two_arms, "STATISTICS_DEPENDENCE_IGNORED")

    def test_zero_respondents(self) -> None:
        request = analyses.proportion(0, 0)
        request["accounting"] |= {"planned": 40, "no_response": 40}
        report = self.assertRefused(request, "STATISTICS_ZERO_RESPONSES")
        self.assertIsNone(report["estimate"])
        self.assertEqual(report["missingness"]["no_response"], 40)
        one_empty_arm = analyses.base()
        one_empty_arm["data"]["arms"][0] |= {"events": 0, "total": 0}
        one_empty_arm["accounting"]["planned"] = 70
        self.assertRefused(one_empty_arm, "STATISTICS_ZERO_RESPONSES")

    def test_significance_is_not_invented_from_missing_trials(self) -> None:
        report = self.assertOutcome(
            analyses.missing_trials(), "INCONCLUSIVE", "STATISTICS_MISSING_DECIDES"
        )
        self.assertEqual(report["uncertainty"]["interval"]["low"], "0.052431", "looks decided")
        self.assertWorstCase(report, "-0.040000", "0.363636")
        # Undeclared losses do not add up.
        hidden = analyses.base()
        hidden["accounting"]["planned"] = 180
        self.assertRefused(hidden, "STATISTICS_DENOMINATOR_MISMATCH")

    def test_a_result_that_survives_the_worst_case(self) -> None:
        request = analyses.proportion(95, 97)
        request["accounting"] |= {"planned": 100, "missing": 3}
        report = self.assertOutcome(request, "SUPPORTED")
        self.assertWorstCase(report, "0.950000", "0.980000")

    def test_worst_case_keeps_the_sampling_error(self) -> None:
        # 65 of 110 is above one half, but its interval reaches down to 0.4975.
        request = analyses.proportion(65, 100)
        request["accounting"] |= {"planned": 110, "missing": 10}
        report = self.assertOutcome(request, "INCONCLUSIVE", "STATISTICS_MISSING_DECIDES")
        self.assertEqual(report["missingness"]["worst_case"]["low"], "0.590909")

    def test_missing_pairs_and_blocks(self) -> None:
        request = analyses.paired() | {"target_half_width": None}
        report = self.assertOutcome(request, "SUPPORTED")
        self.assertEqual(report["uncertainty"]["p_value"], "0.041389")
        request["accounting"] |= {"planned": 55, "missing": 5}
        report = self.assertOutcome(request, "INCONCLUSIVE", "STATISTICS_MISSING_DECIDES")
        self.assertIsNone(report["uncertainty"]["p_value"])
        self.assertWorstCase(report, "0.090909", "0.272727")

        request = analyses.simulated()
        request["accounting"] |= {"planned": 6, "missing": 1}
        few = "STATISTICS_FEW_CLUSTERS"
        report = self.assertOutcome(request, "INCONCLUSIVE", few, "STATISTICS_MISSING_UNBOUNDED")
        self.assertIsNone(report["missingness"]["worst_case"])
        request["data"]["bounds"] = {"low": "0", "high": "6"}
        report = self.assertOutcome(request, "INCONCLUSIVE", few, "STATISTICS_MISSING_DECIDES")
        self.assertWorstCase(report, "2.500000", "3.500000")

    def test_missing_units_with_a_known_arm(self) -> None:
        request = analyses.missing_trials()
        request["missing_arms"] = [0, 30]
        report = assess(request)
        self.assertWorstCase(report, "-0.040000", "0.260000")
        request["missing_arms"] = [10, 10]
        self.assertRefused(request, "STATISTICS_DENOMINATOR_MISMATCH")
        too_many = analyses.base()
        too_many["accounting"] |= {"planned": 5151, "missing": 5001}
        self.assertOutcome(too_many, "INCONCLUSIVE", "STATISTICS_MISSING_UNBOUNDED")

    def test_missing_rows_in_unknown_clusters(self) -> None:
        request = analyses.clustered()
        clusters = [{"events": events, "total": 10} for events in [8, 10] + [9] * 10]
        request["data"]["arms"][0] |= {"events": 108, "total": 120, "clusters": clusters}
        request["accounting"]["planned"] = 120
        self.assertOutcome(request, "SUPPORTED")
        request["accounting"] |= {"planned": 121, "missing": 1}
        self.assertOutcome(request, "INCONCLUSIVE", "STATISTICS_MISSING_UNBOUNDED")

    def test_missing_block_mixture_widens_the_interval(self) -> None:
        result = self.assertOutcome(
            analyses.missing_blocks(),
            "INCONCLUSIVE",
            "STATISTICS_FEW_CLUSTERS",
            "STATISTICS_MISSING_DECIDES",
        )
        self.assertWorstCase(result, "3.714286", "46.571429")
        # With one missing block at 100 the mean is 18 and SE is sqrt(7904 / 42).
        self.assertEqual(result["missingness"]["block_interval_envelope"]["low"], "-15.567357")
        self.assertGreater(float(result["uncertainty"]["interval"]["low"]), 0)

    def test_observed_blocks_must_satisfy_the_sensitivity_bounds(self) -> None:
        request = analyses.missing_blocks()
        request["data"]["bounds"]["high"] = "7"
        self.assertIsNone(self.assertRefused(request, "STATISTICS_BOUNDS_INVALID")["estimate"])

    def test_identical_clusters_and_blocks_do_not_establish_a_zero_width_interval(self) -> None:
        block = analyses.simulated()
        block["data"]["blocks"] = ["3"] * 5
        for request in (analyses.constant_clusters(), block):
            report = self.assertOutcome(
                request,
                "INCONCLUSIVE",
                "STATISTICS_FEW_CLUSTERS",
                "STATISTICS_VARIANCE_UNRESOLVED",
            )
            self.assertIsNotNone(report["estimate"])
            self.assertIsNone(report["uncertainty"]["interval"])

    def test_listed_clusters_require_a_declared_cluster_unit(self) -> None:
        request = analyses.clustered()
        request["data"]["arms"][0] |= {
            "events": 26,
            "clusters": [{"events": e, "total": 10} for e in (10, 10, 6, 0)],
        }
        request["rule"] = analyses.rule(("gt", "0.49"), ("le", "0.49"))
        self.assertOutcome(request, "INCONCLUSIVE", "STATISTICS_FEW_CLUSTERS")
        request["unit_of_analysis"]["clustered_by"] = None
        self.assertIsNone(self.assertRefused(request, "STATISTICS_DEPENDENCE_IGNORED")["estimate"])

    def test_analysis_rule_and_scope_match_the_exact_registered_plan(self) -> None:
        request, plan, history = analyses.registered_analysis()
        report = assess(request, plan=plan, registrations=history["records"])
        self.assertEqual((report["verdict"], report["outcome"]), ("PASS", "SUPPORTED"))
        self.assertEqual(report["rule_commitment"], plan["analysis_rules"]["H1"])
        self.assertEqual(
            rule_commitment(rule_specification(request)),
            plan["analysis_rules"]["H1"],
        )
        request["rule"]["supported_if"]["threshold"] = "0.5"
        report = assess(request, plan=plan, registrations=history["records"])
        self.assertEqual((report["verdict"], report["outcome"]), ("FAIL", "NOT_EVALUABLE"))
        self.assertIn("STATISTICS_RULE_CHANGED", codes(report))

    def test_stale_plan_or_missing_registration_cannot_confirm(self) -> None:
        request, plan, history = analyses.registered_analysis()
        report = assess(
            request, plan=plan | {"question": "Another question?"}, registrations=history["records"]
        )
        self.assertEqual(codes(report), {"STATISTICS_PLAN_MISMATCH"})
        unknown = assess(request, plan=plan)
        self.assertEqual((unknown["verdict"], unknown["outcome"]), ("UNKNOWN", "NOT_EVALUABLE"))
        self.assertEqual(codes(unknown), {"STATISTICS_PLAN_UNVERIFIED"})
        report = assess(
            request, plan=plan, registrations=[history["records"][0] | {"first_result_at": None}]
        )
        self.assertEqual(codes(report), {"STATISTICS_PLAN_UNVERIFIED"})
        self.assertEqual(report["outcome"], "NOT_EVALUABLE")

    def test_rule_digest_does_not_depend_on_the_observations(self) -> None:
        request, _, _ = analyses.registered_analysis()
        expected = rule_commitment(rule_specification(request))
        request["data"]["blocks"][0] = "-5"
        request["rule"]["observed_at"] = "2026-03-01T00:00:00Z"
        self.assertEqual(rule_commitment(rule_specification(request)), expected)
        request["confidence"] = "0.9"
        self.assertNotEqual(rule_commitment(rule_specification(request)), expected)

    def test_rule_digest_pins_arm_direction_and_missing_block_bounds(self) -> None:
        comparison = analyses.base()
        expected = rule_commitment(rule_specification(comparison))
        comparison["data"]["arms"].reverse()
        self.assertNotEqual(rule_commitment(rule_specification(comparison)), expected)

        request, plan, history = analyses.registered_analysis()
        request["data"]["bounds"] = {"low": "-100", "high": "100"}
        report = assess(request, plan=plan, registrations=history["records"])
        self.assertEqual((report["verdict"], report["outcome"]), ("FAIL", "NOT_EVALUABLE"))
        self.assertEqual(codes(report), {"STATISTICS_RULE_CHANGED"})

    def test_precision(self) -> None:
        request = analyses.base() | {"target_half_width": "0.1"}
        report = self.assertOutcome(request, "SUPPORTED", "STATISTICS_PRECISION_MISSED")
        self.assertEqual(report["uncertainty"]["half_width"], "0.140721")

    def test_multiple_comparisons(self) -> None:
        request = analyses.base() | {"family": {"size": 10, "correction": "none"}}
        self.assertRefused(request, "STATISTICS_MULTIPLICITY")
        request["family"]["correction"] = "bonferroni"
        report = self.assertOutcome(request, "INCONCLUSIVE", "STATISTICS_PRECISION_MISSED")
        self.assertEqual(report["uncertainty"]["per_comparison"], "0.995000")
        counted = analyses.enumerated() | {"family": {"size": 10, "correction": "none"}}
        self.assertOutcome(counted, "REFUTED")

    def test_flaws(self) -> None:
        def put(member: str, **changes: Any) -> Callable[[Request], None]:
            return lambda request: request[member].update(changes)

        other = "another population"
        excluded = [{"reason": "too slow", "count": 1, "depends_on_outcome": True}]
        frame = {"population": "all invented tasks"}

        def generalize(selection: str) -> Callable[[Request], None]:
            def change(request: Request) -> None:
                request["claim"] |= frame
                request["observed"]["selection"] = selection

            return change

        def silent(request: Request) -> None:
            request["claim"] |= frame
            request["accounting"] |= {"planned": 160, "no_response": 10}

        def simulation(request: Request) -> None:
            request["claim"] |= frame
            request["error_source"] = "monte_carlo"

        same_sign = {"relation": "ge", "threshold": "1"}
        flaws: list[tuple[Callable[[Request], None], str, str]] = [
            (put("claim", population=other), "STATISTICS_OUT_OF_DOMAIN", "FAIL"),
            (simulation, "STATISTICS_OUT_OF_DOMAIN", "FAIL"),
            (put("claim", horizon=5), "STATISTICS_OUT_OF_DOMAIN", "FAIL"),
            (generalize("convenience"), "STATISTICS_SELECTION_BIAS", "FAIL"),
            (generalize("self_selected"), "STATISTICS_SELECTION_UNSETTLED", "UNKNOWN"),
            (generalize("unknown"), "STATISTICS_SELECTION_UNSETTLED", "UNKNOWN"),
            (silent, "STATISTICS_SELECTION_UNSETTLED", "UNKNOWN"),
            (
                put("accounting", planned=151, excluded=excluded),
                "STATISTICS_SELECTION_BIAS",
                "FAIL",
            ),
            (
                lambda r: r.update(allocation="observational"),
                "STATISTICS_CAUSAL_UNSUPPORTED",
                "FAIL",
            ),
            (lambda r: r.update(confounders=["age"]), "STATISTICS_CAUSAL_UNSUPPORTED", "FAIL"),
            (lambda r: r.update(confidence=None), "STATISTICS_METHOD_UNAVAILABLE", "FAIL"),
            (lambda r: r.update(confidence="1"), "STATISTICS_DATA_INVALID", "FAIL"),
            (lambda r: r.update(rule=None), "STATISTICS_RULE_NOT_FROZEN", "UNKNOWN"),
            (put("rule", plan_digest=None), "STATISTICS_RULE_NOT_FROZEN", "UNKNOWN"),
            (put("rule", frozen_at=None), "STATISTICS_RULE_NOT_FROZEN", "UNKNOWN"),
            (put("rule", frozen_at="2026-01-10T00:00:00Z"), "STATISTICS_RULE_AFTER_RESULT", "FAIL"),
            (put("rule", unit="percent"), "STATISTICS_UNIT_MISMATCH", "FAIL"),
            (put("rule", refuted_if=same_sign), "STATISTICS_RULE_INVALID", "FAIL"),
            (
                lambda r: r["data"]["arms"][0].update(events=81),
                "STATISTICS_DENOMINATOR_MISMATCH",
                "FAIL",
            ),
        ]
        for number, (change, code, verdict) in enumerate(flaws):
            request = analyses.base()
            change(request)
            with self.subTest(number=number, code=code):
                self.assertRefused(request, code, verdict)

    def test_generalizing_from_a_random_sample(self) -> None:
        request = analyses.base()
        self.assertIs(assess(request)["scope"]["generalizes"], False)
        request["claim"]["population"] = "all invented tasks"
        report = self.assertOutcome(request, "SUPPORTED")
        self.assertEqual(report["scope"]["population"], "all invented tasks")
        self.assertIs(report["scope"]["generalizes"], True)
        # A claim that fails is reported for what was observed.
        request["claim"]["population"] = "another population"
        self.assertEqual(assess(request)["scope"]["population"], "the 150 invented tasks")

    def test_association(self) -> None:
        request = analyses.base() | {"allocation": "observational", "confounders": ["age"]}
        request["claim"]["kind"] = "association"
        self.assertOutcome(request, "SUPPORTED", "STATISTICS_CONFOUNDED")
        request["observed"]["horizon"] = request["claim"]["horizon"] = 5
        self.assertOutcome(request, "SUPPORTED", "STATISTICS_CONFOUNDED")

    def test_silent_units_are_disclosed(self) -> None:
        request = analyses.base()
        request["accounting"] |= {
            "planned": 162,
            "no_response": 10,
            "excluded": [{"reason": "duplicate", "count": 2, "depends_on_outcome": False}],
        }
        report = self.assertOutcome(
            request, "INCONCLUSIVE", "STATISTICS_SELECTION_UNSETTLED", "STATISTICS_MISSING_DECIDES"
        )
        self.assertEqual(report["missingness"]["excluded"], 2)

    def test_cluster_counts_must_add_up(self) -> None:
        for change in ({"events": 0}, {"total": 9}, {"events": 11}):
            request = analyses.clustered()
            request["data"]["arms"][0]["clusters"][0] |= change
            self.assertRefused(request, "STATISTICS_DENOMINATOR_MISMATCH")

    def test_boundaries(self) -> None:
        # Ten clusters are enough not to be flagged, and a cluster may be all events.
        request = analyses.proportion(98, 100)
        clusters = [{"events": 10, "total": 10}] * 9 + [{"events": 8, "total": 10}]
        request["data"]["arms"][0]["clusters"] = clusters
        request["unit_of_analysis"]["clustered_by"] = "site"
        self.assertOutcome(request, "SUPPORTED")
        most = analyses.base()
        most["accounting"] |= {"planned": 5150, "missing": 5000}
        most["missing_arms"] = [0, 5000]
        self.assertOutcome(most, "INCONCLUSIVE", "STATISTICS_MISSING_DECIDES")

    def test_equality_needs_a_count(self) -> None:
        request = analyses.enumerated()
        request["rule"] = analyses.rule(("eq", "0.4"), ("gt", "0.4"))
        self.assertOutcome(request, "SUPPORTED")
        sample = analyses.proportion(2, 5)
        sample["rule"] = request["rule"]
        self.assertOutcome(sample, "INCONCLUSIVE")

    def test_data_of_another_kind(self) -> None:
        for kind in ("proportion", "paired_difference", "mean"):
            request = analyses.base()
            request["data"]["kind"] = kind
            self.assertReason("STATISTICS_DATA_INVALID", assess, request)


class FamilyTest(oc_testing.Case):
    def test_holm(self) -> None:
        report = family_report(analyses.family())
        self.assertEqual(
            {test["name"]: (test["adjusted"], test["below_alpha"]) for test in report["tests"]},
            {
                "a": ("0.030000", True),
                "b": ("0.060000", False),
                "c": ("0.060000", False),
                "d": ("0.020000", True),
            },
        )

    def test_a_test_without_a_result_stays_in_the_family(self) -> None:
        request = analyses.family()
        request["tests"][3]["p_value"] = None
        report = family_report(request)
        lost = {"name": "d", "p_value": None, "adjusted": None, "below_alpha": False}
        self.assertEqual(report["tests"][3], lost)
        self.assertEqual(report["tests"][0]["adjusted"], "0.040000", "still four tests")
        unknown = [
            (i["code"], i["subject"]) for i in report["findings"] if i["outcome"] == "UNKNOWN"
        ]
        self.assertEqual(unknown, [("STATISTICS_ZERO_RESPONSES", "d")])
        request["alpha"] = "0.99"
        self.assertIs(family_report(request)["tests"][3]["below_alpha"], False)

    def test_boundaries(self) -> None:
        single = {"planned": 1, "correction": "none", "tests": [{"name": "a", "p_value": "0.05"}]}
        report = family_report(analyses.family() | single)
        self.assertEqual((report["verdict"], report["tests"][0]["below_alpha"]), ("PASS", True))
        certain = single | {"tests": [{"name": "a", "p_value": "1"}]}
        self.assertEqual(family_report(analyses.family() | certain)["verdict"], "PASS")

    def test_refused_families(self) -> None:
        short = analyses.family()
        short["tests"].pop()
        report = family_report(short)
        self.assertEqual(report["verdict"], "FAIL")
        self.assertEqual(codes(report), {"STATISTICS_DENOMINATOR_MISMATCH"})
        self.assertFalse(any(test["below_alpha"] for test in report["tests"]))
        report = family_report(analyses.family() | {"correction": "none"})
        self.assertEqual(codes(report), {"STATISTICS_MULTIPLICITY"})
        for change in ({"alpha": "0"}, {"alpha": "1"}):
            self.assertReason("STATISTICS_DATA_INVALID", family_report, analyses.family() | change)
        request = analyses.family()
        request["tests"][0]["p_value"] = "1.1"
        self.assertReason("STATISTICS_DATA_INVALID", family_report, request)


class LeakageTest(oc_testing.Case):
    def test_separate_splits(self) -> None:
        report = leakage(analyses.splits())
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(report["sizes"], {"development": 3, "evaluation": 2, "confirmation": 2})

    def test_three_kinds_of_overlap(self) -> None:
        report = leakage(analyses.leaking())
        self.assertEqual(
            codes(report),
            {"STATISTICS_LEAKAGE_ID", "STATISTICS_LEAKAGE_GROUP", "STATISTICS_LEAKAGE_CONTENT"},
        )
        overlaps = [(o["ids"], o["groups"], o["contents"]) for o in report["overlaps"]]
        self.assertEqual(overlaps, [(0, 1, 1), (1, 0, 0), (0, 0, 0)])
        self.assertNotIn("case-2", str(report), "a report names no case")

    def test_unsettled_splits(self) -> None:
        for field in ("group", "content_digest"):
            splits = analyses.splits()
            splits["records"][0][field] = None
            report = leakage(splits)
            self.assertEqual(report["verdict"], "UNKNOWN")
            self.assertEqual(codes(report), {"STATISTICS_SPLIT_UNKNOWN"})
        splits = analyses.splits() | {"grouped": False}
        splits["records"][0]["group"] = None
        self.assertEqual(leakage(splits)["verdict"], "PASS")
        splits["records"] = splits["records"][:4]
        self.assertEqual(leakage(splits)["verdict"], "PASS")
        splits["records"].pop()
        self.assertEqual(codes(leakage(splits)), {"STATISTICS_SPLIT_EMPTY"})

    def test_case_listed_twice_in_one_split(self) -> None:
        splits = analyses.splits()
        splits["records"].append(splits["records"][0])
        self.assertEqual(codes(leakage(splits)), {"STATISTICS_DENOMINATOR_MISMATCH"})


class CommandTest(oc_testing.Case):
    def test_fixture_matches_its_generator(self) -> None:
        self.assertEqual(oc_testing.read_tree(analyses.FIXTURE), analyses.fixture())

    def test_exit_codes(self) -> None:
        for action, name, code in (
            ("assess", "difference", 0),
            ("assess", "enumerated", 0),  # a refuted claim is a sound result
            ("assess", "missing-trials", 0),
            ("family", "family", 0),
            ("leakage", "splits", 0),
            ("leakage", "splits-leaking", 3),
        ):
            path = str(analyses.FIXTURE / f"{name}.json")
            found, report = oc_testing.run_cli("statistics", action, path)
            self.assertEqual(found, code, name)
            self.assertEqual(oc_testing.run_cli("statistics", action, path), (found, report))
        path = self.tempdir() / "request.json"
        path.write_bytes(analyses.pretty(analyses.base() | {"rule": None}).encode())
        self.assertEqual(oc_testing.run_cli("statistics", "assess", str(path))[0], 4)
