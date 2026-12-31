from __future__ import annotations

import copy
from dataclasses import replace
from unittest.mock import Mock

import oc_testing
from oc.core.canonical import digest_bytes, load_file, pretty
from oc.core.cli import NO_DECISION, OK
from oc.core.interfaces import RightsDecision, RightsResult
from oc.core.schema import validate
from oc.review.ledger import ReviewLedger
from oc.rights.policy import RightsPolicy
from oc.systems.apportionment import allocate, compare_houses
from oc.systems.catalog import catalog
from oc.systems.delegation import resolve
from oc.systems.evidence import DATA, Register
from oc.systems.games import equilibrium, incentive_check
from oc.systems.governance import Governance, governance
from oc.systems.process import assess
from oc.systems.process_evidence import LocalSnapshots, ProcessAccess, verify_rule
from oc.systems.social_choice import pairwise, sortition
from oc.systems.tally import count
from rights import website
from systems import cases
from systems import governance_cases as sample

ROOT = oc_testing.FIXTURES / "systems" / "governance"
NOW = "2026-06-01T00:00:00Z"
PIN = digest_bytes(b"synthetic mocked policy revision")


class Exercises(oc_testing.Case):
    def test_public_scientific_questions(self):
        for exercise in load_file(ROOT / "exercises.json")["cases"]:
            with self.subTest(case=exercise["case_id"]):
                args = [
                    "systems",
                    *(str(ROOT / a) if a.endswith(".json") else a for a in exercise["command"]),
                ]
                code, found = oc_testing.run_cli(*args)
                self.assertEqual(code, OK)
                self.assertEqual((code, found), oc_testing.run_cli(*args))
                value = found
                for item in exercise["path"]:
                    value = value[item]
                self.assertEqual(value, exercise["expected"])

    def test_all_eight_tied_options_with_a_declared_rule(self):
        case = sample.large_runoff()
        result = count(case)
        validate(result, "v1/systems/decision_result.schema.json")
        self.assertEqual(result["result"], ["a"])
        self.assertEqual(result["results_under_other_tie_orders"], [[x] for x in "bcdefgh"])
        self.assertEqual(len(result["rounds"]), 8)
        case["rule"].update(tie_rule=None, tie_order=[])
        result = count(case)
        self.assertEqual(result["outcome"], "UNDETERMINED")
        self.assertEqual(result["results_under_other_tie_orders"], [[x] for x in "abcdefgh"])

    def test_approval_counts_ballots_and_rejects_mixed_formats(self):
        case = sample.approval()
        result = count(case)
        validate(result, "v1/systems/decision_result.schema.json")
        self.assertEqual(result["rounds"][0], {"apple": 4, "birch": 7, "cedar": 5})
        self.assertEqual(result["shares"], {"winner_percent_of_all_ballots": "70.00"})
        case["ballots"][0]["ranking"] = ["apple"]
        self.assertReason("SYSTEMS_CASE_INVALID", count, case)

    def test_threshold_uses_exact_inequality_and_unknown_electorate(self):
        case = sample.threshold("VALID_BALLOTS")
        self.assertEqual(count(case)["result"], ["adopted"])  # six of nine is exactly two thirds
        case["rule"]["threshold"]["operator"] = "STRICTLY_MORE"
        self.assertEqual(count(case)["result"], ["not-adopted"])
        case["rule"]["threshold"]["base"] = "ELIGIBLE"
        case["eligible"] = None
        result = count(case)
        self.assertEqual(result["outcome"], "UNDETERMINED")
        self.assertEqual(result["reason_codes"], ["SYSTEMS_ELECTORATE_UNKNOWN"])
        validate(result, "v1/systems/decision_result.schema.json")
        case["rule"]["threshold"]["numerator"] = 4
        self.assertReason("SYSTEMS_CASE_INVALID", count, case)

    def test_methods_quota_and_tie_boundary(self):
        for method, expected in (
            ("LARGEST_REMAINDER", {"apple": 3, "birch": 2, "cedar": 0}),
            ("DHONDT", {"apple": 3, "birch": 2, "cedar": 0}),
            ("SAINTE_LAGUE", {"apple": 3, "birch": 2, "cedar": 0}),
        ):
            with self.subTest(method=method):
                result = allocate(sample.seats(5, method))
                self.assertEqual(result["allocation"], expected)
                self.assertEqual(sum(result["allocation"].values()), 5)
        for method in ("LARGEST_REMAINDER", "DHONDT", "SAINTE_LAGUE"):
            tied = sample.seats(1, method) | {
                "groups": [{"group": "a", "weight": 1}, {"group": "b", "weight": 1}],
                "tie_order": [],
            }
            self.assertEqual(allocate(tied)["status"], "NO_DECISION")
            self.assertEqual(allocate(tied | {"seats": 2})["allocation"], {"a": 1, "b": 1})
            self.assertEqual(
                allocate(tied | {"tie_order": ["b", "a"]})["allocation"], {"a": 0, "b": 1}
            )

    def test_divisor_choices_can_change_representation(self):
        dhondt = allocate(sample.seats(6, "DHONDT"))["allocation"]
        webster = allocate(sample.seats(6, "SAINTE_LAGUE"))["allocation"]
        self.assertEqual(dhondt, {"apple": 4, "birch": 2, "cedar": 0})
        self.assertEqual(webster, {"apple": 3, "birch": 2, "cedar": 1})
        lopsided = sample.seats(5, "DHONDT") | {
            "groups": [
                {"group": name, "weight": weight}
                for name, weight in (("a", 8), ("b", 1), ("c", 1), ("d", 1), ("e", 1))
            ],
            "tie_order": [],
        }
        self.assertFalse(allocate(lopsided)["representation"][0]["within_quota"])

    def test_house_comparison_requires_fixed_scope_and_weights(self):
        left, right = sample.seats(4), sample.seats(5)
        for changed in (
            right | {"method": "DHONDT"},
            right | {"groups": right["groups"][:-1]},
            right | {"scope": sample.SCOPE | {"population": "Another invented council"}},
        ):
            if len(changed["groups"]) == 2:
                changed["tie_order"] = changed["tie_order"][:-1]
            self.assertEqual(
                compare_houses(left, changed)["reason"], "HOUSE_COMPARISON_SCOPE_MISMATCH"
            )
        self.assertEqual(compare_houses(left, right)["groups_losing_seats"], ["cedar"])

    def test_incomplete_games_are_refused_and_mixed_equilibria_stay_open(self):
        fake = sample.game()
        self.assertReason(
            "SYSTEMS_CASE_INVALID", equilibrium, fake | {"payoffs": fake["payoffs"][:-1]}
        )
        matching = [(1, -1), (-1, 1), (-1, 1), (1, -1)]
        for row, values in zip(fake["payoffs"], matching, strict=True):
            row["utilities"] = list(values)
        report = equilibrium(fake)
        self.assertEqual(report["status"], "NO_PURE_EQUILIBRIUM")
        self.assertEqual(report["unilateral_deviations_checked"], 8)

    def test_true_type_utility_and_complete_reporting_table(self):
        mechanism = sample.mechanism()
        self.assertEqual(incentive_check(mechanism)["profitable_deviations"], 1)
        mechanism["players"][0]["utilities"][0]["outcomes"]["permit"] = -1
        self.assertEqual(incentive_check(mechanism)["status"], "HOLDS_IN_TABLE")
        mechanism["rule"][0]["outcome"] = "unsupported"
        self.assertReason("SYSTEMS_CASE_INVALID", incentive_check, mechanism)

    def test_delegation_mode_and_sortition_checks(self):
        case = sample.delegated()
        result = resolve(case | {"mode": "SINGLE_HOP"})
        self.assertEqual(result["counted_weight_by_option"]["apple"], 6)
        self.assertEqual(resolve(case)["counted_weight_by_option"]["apple"], 10)
        case["electors"][0]["delegate"] = "unknown"
        self.assertReason("SYSTEMS_CASE_INVALID", resolve, case)
        self.assertEqual(sortition(sample.draw())["inclusion_probability_per_person"], "2/5")
        self.assertReason("SYSTEMS_CASE_INVALID", sortition, sample.draw() | {"seats": 6})
        truncated = sample.cycle()
        truncated["ballots"][0]["ranking"].pop()
        self.assertReason("SYSTEMS_CASE_INVALID", pairwise, truncated)


class Ontology(oc_testing.Case):
    def test_technical_majorities_do_not_certify_institutions(self):
        code, result = oc_testing.run_cli("systems", "governance", "majority@binary-v1", "raft")
        self.assertEqual(code, OK)
        self.assertEqual(result["comparison_scope"], "CROSS_DOMAIN_DESCRIPTIVE")
        self.assertEqual(result["transfer_of_guarantees"], "NOT_ESTABLISHED")
        self.assertTrue(result["right"]["sources"])
        self.assertEqual(result["left"]["facets"]["fairness"]["basis"], "THEORETICAL")
        dimensions = {item["dimension"]: item for item in result["dimensions"]}
        self.assertEqual(
            dimensions["participation"]["right"]["technical_context"], ["membership", "quorum"]
        )
        self.assertEqual(
            dimensions["representation"]["right"]["institutional_status"], "OUTSIDE_TECHNICAL_SCOPE"
        )

    def test_theorems_and_observations_are_separated(self):
        profiles = governance()
        arrow = profiles.view("arrow@standard-v1")
        self.assertEqual(arrow["definition"]["basis"], "THEORETICAL")
        self.assertEqual(arrow["recorded_observations"], [])
        maine = profiles.view("ranked-choice@irv-v1")["recorded_observations"][0]
        self.assertEqual(maine["basis"], "OBSERVATION")
        self.assertIn("Maine 2018", maine["scope"])
        council = profiles.view("supermajority@threshold-v1")["recorded_observations"][0]
        self.assertIn("1957", council["scope"])

    def test_stale_source_observation_and_profile_are_refused(self):
        data = load_file(DATA / "governance.json")
        stale = copy.deepcopy(data)
        stale["citations"][0]["source_revision"] = "fixture:stale"
        self.assertReason("EVIDENCE_STALE", Governance, stale, catalog())
        observed = next(row for row in data["profiles"] if row["observations"])
        observed["observations"][0]["digest"] = PIN
        self.assertReason("EVIDENCE_STALE", Governance, data, catalog())
        self.assertReason("EVIDENCE_STALE", governance().view, "arrow@old")


class ProcessEvidence(oc_testing.Case):
    def setUp(self):
        self.record, evidence, data = sample.witnessed_records()
        self.register = Register(evidence)
        self.rights = Mock()
        self.rights.evaluate.return_value = RightsDecision(RightsResult.ALLOW, PIN, PIN)
        self.reader = Mock()
        self.reader.read.return_value = data
        self.access = ProcessAccess(self.rights, self.reader, "operator", NOW, PIN)

    def test_exact_metadata_and_both_rights_scopes(self):
        result = verify_rule(self.record, self.register, self.register.digest, self.access)
        self.assertEqual(result["status"], "VERIFIED_RECORD_BINDING")
        self.assertEqual(result["verified_rule_version"], "two")
        self.assertEqual(result["verified_adoption_at"], "2026-04-01T00:00:00Z")
        self.assertEqual(len(result["verified_sources"]), 2)
        self.assertEqual(self.rights.evaluate.call_count, 4)
        self.assertIsNone(self.rights.evaluate.call_args_list[0].args[1])
        self.assertIsNotNone(self.rights.evaluate.call_args_list[1].args[1])

    def test_malformed_span_used_to_pass_the_descriptive_reader(self):
        record = copy.deepcopy(self.record)
        record["stages"][1]["citations"][0]["locator"]["span_digest"] = PIN
        self.assertEqual(assess(record, self.register)["rule_version_at_decision"], "two")
        result = verify_rule(record, self.register, self.register.digest, self.access)
        self.assertIsNone(result["verified_rule_version"])
        self.assertEqual(result["reason_codes"], ["DIGEST_MISMATCH"])

    def test_underlying_date_mismatch_even_when_digests_are_correct(self):
        record, evidence, data = sample.witnessed_records(adopted_at="2026-03-31T23:59:59Z")
        self.reader.read.return_value = data
        adopted = Register(evidence)
        result = verify_rule(record, adopted, adopted.digest, self.access)
        self.assertEqual(result["reason_codes"], ["SYSTEMS_PROCESS_EVIDENCE_CONFLICT"])
        self.assertIsNone(result["verified_rule_version"])

    def test_expired_denied_or_stale_access_precedes_read(self):
        for result, revision, expires, reason in (
            (RightsResult.DENY, PIN, None, "RIGHTS_DENIED"),
            (RightsResult.UNKNOWN, PIN, None, "RIGHTS_UNKNOWN"),
            (RightsResult.ALLOW, PIN, NOW, "RIGHTS_UNKNOWN"),
            (RightsResult.ALLOW, self.register.digest, None, "RIGHTS_UNKNOWN"),
        ):
            with self.subTest(reason=reason, result=result):
                self.rights.evaluate.return_value = RightsDecision(
                    result, revision, PIN, expires=expires
                )
                report = verify_rule(self.record, self.register, self.register.digest, self.access)
                self.assertEqual(report["reason_codes"], [reason])
        stale = verify_rule(self.record, self.register, PIN, self.access)
        self.assertEqual(stale["reason_codes"], ["EVIDENCE_STALE"])
        future = verify_rule(
            self.record,
            self.register,
            self.register.digest,
            replace(self.access, as_of="2026-03-01T00:00:00Z"),
        )
        self.assertEqual(future["reason_codes"], ["SYSTEMS_ADOPTION_AFTER_CUTOFF"])
        self.reader.read.assert_not_called()

    def test_prose_cannot_establish_a_structured_binding(self):
        self.reader.read.return_value = cases.MINUTES
        register = Register(cases.evidence())
        record = cases.process()
        decision = verify_rule(record, register, register.digest, self.access)
        self.assertEqual(decision["reason_codes"], ["SYSTEMS_PROCESS_BINDING_MISSING"])
        self.assertIsNone(decision["verified_rule_version"])

    def test_secondary_record_cannot_supply_a_primary_adoption_binding(self):
        authored, evidence, data = sample.witnessed_records()
        evidence["sources"][-1]["role"] = "SECONDARY"
        self.reader.read.return_value = data
        group = Register(evidence)
        result = verify_rule(authored, group, group.digest, self.access)
        self.assertEqual(result["reason_codes"], ["SYSTEMS_PROCESS_BINDING_MISSING"])

    def test_cli_with_real_local_rights_policy(self):
        policy_doc = website.policy()
        policy_doc["scopes"] = [
            {
                "repository": "onConsensus/synthetic",
                "revisions": ["fixture:systems-v1"],
                "min_sensitivity": "public",
                "rules": [website.rule("attested", ["attestations.jsonl"], "mit")],
                "spans": [],
            }
        ]
        ledger = website.confirmations(policy_doc)
        policy = RightsPolicy(policy_doc, ReviewLedger(ledger.document))
        local = self.tempdir()
        oc_testing.write_tree(
            local,
            {
                "policy.json": pretty(policy_doc).encode(),
                "reviews.json": pretty(ledger.document).encode(),
            },
        )
        args = (
            "systems",
            "verify-process",
            str(ROOT / "process.json"),
            "--evidence",
            str(ROOT / "evidence.json"),
            "--evidence-digest",
            self.register.digest,
            "--policy",
            str(local / "policy.json"),
            "--policy-revision",
            policy.revision,
            "--as-of",
            NOW,
            "--audience",
            "operator",
            "--sources",
            str(ROOT / "sources"),
        )
        code, result = oc_testing.run_cli(*args)
        self.assertEqual((code, result["reason_codes"]), (NO_DECISION, ["RIGHTS_UNKNOWN"]))
        code, result = oc_testing.run_cli(*args, "--reviews", str(local / "reviews.json"))
        self.assertEqual((code, result["status"]), (OK, "VERIFIED_RECORD_BINDING"))
        source = self.register.entries["src.attested"].source
        self.assertEqual(
            LocalSnapshots(ROOT / "sources").read(source), self.reader.read.return_value
        )
