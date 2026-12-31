import oc_testing
from oc.systems.evidence import Register
from oc.systems.process import assess
from oc.systems.quorum import (
    at_least_two_thirds,
    has_majority,
    intersection,
    more_than_two_thirds,
    quorums_of_size,
)
from oc.systems.tally import count, percent
from systems import cases

FIXTURE = oc_testing.FIXTURES / "systems"


class Counting(oc_testing.Case):
    def test_a_missing_tie_rule_is_not_filled_in(self):
        result = count(cases.cases()["tie-without-rule"])
        self.assertEqual(result["outcome"], "UNDETERMINED")
        self.assertEqual(result["reason_codes"], ["SYSTEMS_TIE_RULE_MISSING"])
        self.assertEqual(result["result"], [])
        self.assertEqual(result["results_under_other_tie_orders"], [["apple"], ["birch"]])

    def test_a_stated_order_settles_the_tie_and_keeps_the_alternative(self):
        result = count(cases.cases()["tie-with-order"])
        self.assertEqual((result["outcome"], result["result"]), ("DETERMINED", ["birch"]))
        self.assertEqual(result["results_under_other_tie_orders"], [["apple"]])

    def test_an_elimination_tie_can_decide_the_winner(self):
        # Without birch, cedar beats apple 6 to 5. Without cedar, apple beats birch 8 to 3.
        result = count(cases.cases()["runoff-elimination-tie"])
        self.assertEqual(result["outcome"], "UNDETERMINED")
        self.assertEqual(result["results_under_other_tie_orders"], [["apple"], ["cedar"]])
        self.assertEqual(len(result["rounds"]), 1)

    def test_a_tie_that_changes_nothing_does_not_block_the_result(self):
        tie = cases.ballots((4, "apple"), (2, "birch apple"), (2, "cedar apple"))
        result = count(cases.case("harmless", "INSTANT_RUNOFF", ballots=tie))
        self.assertEqual((result["outcome"], result["result"]), ("DETERMINED", ["apple"]))
        self.assertEqual(result["ties"], [{"round": 1, "tied": ["birch", "cedar"]}])

    def test_shares_do_not_depend_on_names_when_a_tie_is_open(self):
        # Apple wins either way, with 60 or 54.55 percent of the last round.
        for one, two in (("cedar", "damson"), ("damson", "cedar")):
            votes = cases.ballots((5, "apple"), (4, "birch"), (1, f"{one} apple"), (1, two))
            case = cases.case("open", "INSTANT_RUNOFF", ballots=votes)
            result = count(case | {"options": ["apple", "birch", "cedar", "damson"]})
            self.assertEqual(result["result"], ["apple"])
            self.assertEqual((result["shares"], len(result["rounds"])), ({}, 1))

    def test_the_winning_share_depends_on_the_denominator(self):
        votes = cases.ballots((4, "apple"), (3, "birch"), (2, "cedar"))
        result = count(cases.case("exhausted", "INSTANT_RUNOFF", ballots=votes))
        self.assertEqual(result["result"], ["apple"])
        self.assertEqual(
            result["shares"],
            {"winner_percent_of_continuing": "57.14", "winner_percent_of_all_ballots": "44.44"},
        )

    def test_a_minimum_number_of_members_is_separate_from_weight(self):
        case = cases.cases()["council-minimum"]
        self.assertEqual(count(case)["result"], ["not-adopted"])
        case["rule"]["minimum_affirmative"] = 2
        self.assertEqual(count(case)["result"], ["adopted"])

    def test_the_recorded_council_numbers(self):
        weights = {"be": 2, "de": 4, "fr": 4, "it": 4, "lu": 1, "nl": 2}
        for minimum, expected in ((0, 14), (4, 13)):
            passed = 0
            for mask in range(64):
                votes = [
                    (name, weight, "AFFIRMATIVE" if mask >> bit & 1 else "NEGATIVE")
                    for bit, (name, weight) in enumerate(weights.items())
                ]
                case = cases.case(
                    "council",
                    "WEIGHTED_THRESHOLD",
                    rule={"quota": 12, "minimum_affirmative": minimum},
                    members=cases.members(*votes),
                )
                passed += count(case)["result"] == ["adopted"]
            self.assertEqual(passed, expected)

    def test_seats(self):
        result = count(cases.cases()["seat-remainder-tie"])
        self.assertEqual(result["outcome"], "UNDETERMINED")
        self.assertEqual(len(result["results_under_other_tie_orders"]), 3)
        votes = cases.ballots((7, "apple"), (4, "birch"), (1, "cedar"))
        result = count(cases.case("seats", "LARGEST_REMAINDER", rule={"seats": 5}, ballots=votes))
        self.assertEqual(result["result"], ["apple:3", "birch:2", "cedar:0"])

    def test_participation(self):
        votes = cases.ballots((3, "apple"), (1, ""))
        short = cases.case("short", ballots=votes, rule={"participation_quorum": 5})
        result = count(short)
        self.assertEqual(result["result"], ["no-decision"])
        self.assertIn("SYSTEMS_QUORUM_NOT_MET", result["reason_codes"])
        unknown = count(cases.case("unknown", ballots=votes, eligible=None))
        self.assertIsNone(unknown["participation"]["turnout_percent"])
        self.assertIn("SYSTEMS_ELECTORATE_UNKNOWN", unknown["reason_codes"])
        blank = count(cases.case("blank", ballots=cases.ballots((2, ""))))
        self.assertEqual(blank["outcome"], "UNDETERMINED")

    def test_invalid_cases(self):
        votes = cases.ballots((3, "apple"))
        order = {"tie_rule": "DECLARED_ORDER", "tie_order": ["apple"]}
        for name, case in {
            "ranking outside the options": cases.case("a", ballots=cases.ballots((1, "oak"))),
            "too many voters": cases.case("b", ballots=cases.ballots((13, "apple"))),
            "partial order": cases.case("c", ballots=votes, rule=order),
            "quota on ballots": cases.case("d", ballots=votes, rule={"quota": 2}),
            "no ballots": cases.case("e"),
            "seats missing": cases.case("f", "LARGEST_REMAINDER", ballots=votes),
        }.items():
            with self.subTest(name):
                self.assertReason("SYSTEMS_CASE_INVALID", count, case)

    def test_cli(self):
        for name, expected in (("tie-without-rule", 4), ("tie-with-order", 0)):
            path = str(FIXTURE / f"case-{name}.json")
            first = oc_testing.run_cli("systems", "count", path)
            self.assertEqual(first[0], expected)
            self.assertEqual(first, oc_testing.run_cli("systems", "count", path))

    def test_percent_is_exact(self):
        self.assertEqual(percent(142440, 281371), "50.62")
        self.assertEqual(percent(142440, 296077), "48.11")


class Process(oc_testing.Case):
    def assess(self, **changes):
        return assess(cases.process() | changes, Register(cases.evidence()))

    def test_stages_are_not_inferred_from_each_other(self):
        result = self.assess()
        self.assertEqual(
            [row["state"] for row in result["stages"]],
            ["EVIDENCED", "EVIDENCED", "CLAIMED_WITHOUT_EVIDENCE"],
        )
        self.assertIn("SYSTEMS_STAGE_NOT_EVIDENCED", result["reason_codes"])
        self.assertEqual(self.assess(stages=[])["stages"][2]["state"], "NOT_RECORDED")

    def test_the_rule_in_force_at_the_boundary(self):
        result = self.assess()
        self.assertEqual(result["rule_version_at_decision"], "two")
        self.assertEqual(result["rule_version_outcome"], "RECORDED")
        self.assertEqual(result["rule_version_citations"], [cases.cite(10)])
        self.assertEqual(
            result["adoption_citations"],
            [{"at": "2026-04-01T00:00:00Z", "citations": [cases.cite(4, minutes=True)]}],
        )

    def test_conflicting_decision_date_cannot_select_an_earlier_rule(self):
        args = (
            "systems", "process", str(FIXTURE / "process-conflicting-date.json"),
            "--evidence", str(FIXTURE / "evidence.json"),
        )  # fmt: skip
        code, result = oc_testing.run_cli(*args)
        self.assertEqual(code, 0)
        self.assertEqual((code, result), oc_testing.run_cli(*args))
        self.assertIsNone(result["rule_version_at_decision"])
        self.assertEqual(result["rule_version_outcome"], "NO_DECISION")
        self.assertEqual(result["rule_version_citations"], [])
        self.assertIn("SYSTEMS_DECISION_DATE_CONFLICT", result["reason_codes"])
        self.assertEqual(
            result["stages"][1],
            {
                "stage": "ADOPTED",
                "state": "EVIDENCED",
                "at": ["2026-04-01T00:00:00Z"],
                "claimed_at": ["2026-02-01T00:00:00Z"],
            },
        )

    def test_uncited_adoption_never_establishes_a_decision_date(self):
        stages = cases.process()["stages"]
        stages[1]["citations"] = []
        result = self.assess(stages=stages)
        self.assertIsNone(result["rule_version_at_decision"])
        self.assertIn("SYSTEMS_DECISION_DATE_UNEVIDENCED", result["reason_codes"])
        self.assertEqual(result["stages"][1]["at"], [])
        self.assertEqual(result["stages"][1]["claimed_at"], ["2026-04-01T00:00:00Z"])

    def test_two_cited_adoption_dates_stay_unresolved_even_in_one_rule_interval(self):
        stages = cases.process()["stages"]
        stages.append(stages[1] | {"at": "2026-04-02T00:00:00Z", "citations": [cases.cite(8)]})
        result = self.assess(stages=stages)
        self.assertIsNone(result["rule_version_at_decision"])
        self.assertIn("SYSTEMS_DECISION_DATE_CONFLICT", result["reason_codes"])
        self.assertEqual(len(result["stages"][1]["at"]), 2)

    def test_duplicate_record_of_same_adoption_date_preserves_determination(self):
        stages = cases.process()["stages"]
        stages.append(stages[1].copy())
        result = self.assess(stages=stages)
        self.assertEqual(result["rule_version_at_decision"], "two")
        self.assertEqual(result["stages"][1]["at"], ["2026-04-01T00:00:00Z"])

    def test_missing_and_overlapping_rule_versions(self):
        rules = cases.process()["rule_versions"]
        for versions, code in (
            (rules[:1], "SYSTEMS_RULE_VERSION_UNKNOWN"),
            ([rules[0] | {"in_force_until": None}, rules[1]], "SYSTEMS_RULE_VERSIONS_OVERLAP"),
            ([rules[1] | {"citations": []}], "SYSTEMS_RULE_VERSION_UNKNOWN"),
            (
                [rules[0] | {"in_force_until": None, "citations": []}, rules[1]],
                "SYSTEMS_RULE_VERSIONS_OVERLAP",
            ),
        ):
            result = self.assess(rule_versions=versions)
            self.assertIsNone(result["rule_version_at_decision"])
            self.assertIn(code, result["reason_codes"])

    def test_stage_order(self):
        stages = cases.process()["stages"]
        stages[1]["at"] = "2026-01-01T00:00:00Z"
        self.assertIn("SYSTEMS_STAGE_ORDER", self.assess(stages=stages)["reason_codes"])

    def test_conflicting_readings_are_both_kept(self):
        result = self.assess()
        self.assertEqual(result["interpretations"][0]["state"], "DISPUTED")
        self.assertEqual(len(result["interpretations"][0]["readings"]), 2)

    def test_turnout_says_nothing_about_legitimacy(self):
        result = self.assess()
        self.assertEqual(result["participation"]["turnout_percent"], "83.33")
        self.assertIsNotNone(result["structure"]["legitimacy"]["gap"])

    def test_turnout_needs_evidence(self):
        for change in ({"eligible": None}, {"citations": []}):
            seen = cases.process()["participation"] | change
            result = self.assess(participation=seen)
            self.assertIsNone(result["participation"]["turnout_percent"])

    def test_stale_fixture_through_the_cli(self):
        code, output = oc_testing.run_cli(
            "systems", "process", str(FIXTURE / "process-stale-rule.json"),
            "--evidence", str(FIXTURE / "evidence.json"),
        )  # fmt: skip
        self.assertEqual(code, 0)
        self.assertIn("SYSTEMS_RULE_VERSION_UNKNOWN", output["reason_codes"])


class Quorums(oc_testing.Case):
    def test_the_recorded_enumeration(self):
        five = "abcde"
        for first, second, pairs, failing in ((3, 3, 100, 0), (4, 2, 50, 0), (3, 2, 100, 10)):
            result = intersection(quorums_of_size(five, first), quorums_of_size(five, second))
            self.assertEqual((result["pairs"], result["failing_pairs"]), (pairs, failing))

    def test_the_witness_is_the_smallest(self):
        result = intersection([("a", "b", "c"), ("a",)], [("d", "e"), ("b",)])
        self.assertEqual(result["witness"], [["a"], ["b"]])

    def test_repeats_and_strangers_do_not_help(self):
        self.assertFalse(has_majority(["a", "a", "x", "y"], "abc"))
        self.assertFalse(has_majority([], ""))

    def test_the_two_thirds_rules_differ_at_the_boundary(self):
        weights = {"a": 1, "b": 1, "c": 1}
        self.assertTrue(at_least_two_thirds("ab", weights))
        self.assertFalse(more_than_two_thirds("ab", weights))

    def test_limits(self):
        self.assertReason("SYSTEMS_CASE_INVALID", intersection, [], [("a",)])
        self.assertReason("SYSTEMS_TOO_LARGE", quorums_of_size, "abcdefghijklm", 2)
