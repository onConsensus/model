"""Design rules, amendments, the checklist and the command line."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import oc_testing
from design import plans
from manifest import archive
from oc.design.cases import case_ledger, plan_digest
from oc.design.protocol import compare_protocols, protocol_ledger, read_protocol
from oc.design.review import amend, checklist, review

type Plan = dict[str, Any]


def required(report: dict[str, Any]) -> set[str]:
    return {i["code"] for i in report["findings"] if i["required"] and i["code"]}


def advisory(report: dict[str, Any]) -> set[str]:
    return {i["code"] for i in report["findings"] if not i["required"] and i["code"]}


class ReviewTest(oc_testing.Case):
    def review(self, plan: Plan, scored: str | None = None) -> dict[str, Any]:
        return review(plan, [plans.record(plan, scored)])

    def test_sound_plans(self) -> None:
        for plan in (plans.sampled(), plans.sweep()):
            report = self.review(plan)
            self.assertEqual((report["verdict"], report["supports"]), ("PASS", "confirmation"))
            self.assertIs(report["authorizes_execution"], False)

    def test_each_flaw_has_its_own_code(self) -> None:
        def edit(member: str, **changes: Any) -> Callable[[Plan], None]:
            return lambda plan: plan[member].update(changes)

        def put(**changes: Any) -> Callable[[Plan], None]:
            return lambda plan: plan.update(changes)

        sampled, sweep = plans.sampled, plans.sweep
        second = sampled()["endpoints"][0] | {"name": "longest-wait"}
        endpoints = [sampled()["endpoints"][0], second]
        outcome_rule = {"id": "slow-days", "rule": "drop slow days", "uses_outcome": True}
        flaws: list[tuple[Callable[[], Plan], Callable[[Plan], None], str]] = [
            (sampled, edit("hypothesis", null=None), "DESIGN_HYPOTHESIS_INCOMPLETE"),
            (sampled, edit("hypothesis", refuted_by=None), "DESIGN_HYPOTHESIS_INCOMPLETE"),
            (sampled, put(baseline=None), "DESIGN_BASELINE_MISSING"),
            (sampled, put(baseline="three"), "DESIGN_BASELINE_MISSING"),
            (sampled, put(endpoints=[second | {"role": "secondary"}]), "DESIGN_ENDPOINT_MISSING"),
            (sampled, put(controls=sampled()["controls"][1:]), "DESIGN_CONTROL_MISSING"),
            (sampled, edit("allocation", seed_rule=None), "DESIGN_ALLOCATION_UNSPECIFIED"),
            (sampled, edit("uncertainty", clustered_by=None), "DESIGN_DEPENDENCE_IGNORED"),
            (sweep, edit("unit", observation="customer"), "DESIGN_DEPENDENCE_IGNORED"),
            (sweep, edit("repeats", per_case=3, seeds="shared"), "DESIGN_DEPENDENCE_IGNORED"),
            (sweep, edit("repeats", per_case=3, independent=False), "DESIGN_DEPENDENCE_IGNORED"),
            (sampled, edit("size", alpha=None), "DESIGN_SIZE_UNJUSTIFIED"),
            (sampled, edit("size", alpha="0"), "DESIGN_SIZE_UNJUSTIFIED"),
            (sampled, edit("size", power="1"), "DESIGN_SIZE_UNJUSTIFIED"),
            (sampled, edit("size", smallest_effect="0"), "DESIGN_SIZE_UNJUSTIFIED"),
            (sampled, edit("size", basis="precision"), "DESIGN_SIZE_UNJUSTIFIED"),
            (
                sampled,
                edit("size", basis="enumeration", power_not_applicable="claimed"),
                "DESIGN_SIZE_UNJUSTIFIED",
            ),
            (sweep, edit("size", power_not_applicable=None), "DESIGN_SIZE_UNJUSTIFIED"),
            (sampled, edit("uncertainty", method=None), "DESIGN_UNCERTAINTY_MISMATCH"),
            (sampled, edit("uncertainty", source="none"), "DESIGN_UNCERTAINTY_MISMATCH"),
            (sweep, edit("uncertainty", source="sampling"), "DESIGN_UNCERTAINTY_MISMATCH"),
            (sweep, put(contrasts=2), "DESIGN_MULTIPLICITY_INCOMPLETE"),
            (
                sampled,
                lambda plan: plan.update(
                    endpoints=endpoints,
                    multiplicity=plan["multiplicity"] | {"family_size": 2},
                ),
                "DESIGN_MULTIPLICITY_UNCORRECTED",
            ),
            (
                sampled,
                edit("stopping", outcome_dependent=True),
                "DESIGN_STOPPING_OUTCOME_DEPENDENT",
            ),
            (
                sampled,
                edit("stopping", kind="sequential", interim_looks=2),
                "DESIGN_STOPPING_OUTCOME_DEPENDENT",
            ),
            (
                sampled,
                edit("stopping", interim_looks=2, adjustment="alpha spending"),
                "DESIGN_STOPPING_OUTCOME_DEPENDENT",
            ),
            (sampled, put(exclusions=[outcome_rule]), "DESIGN_EXCLUSION_OUTCOME_DEPENDENT"),
            (sampled, edit("exposure", data="scored"), "DESIGN_POST_HOC"),
            (
                sampled,
                edit("exposure", holdouts=[{"id": "days", "scored_by": ["a pilot"]}]),
                "DESIGN_HOLDOUT_REUSED",
            ),
            (sampled, put(**{"class": "replication"}), "DESIGN_REPLICATION_TARGET_MISSING"),
            (sampled, edit("cases", planned_cases=40), "DESIGN_CASE_COUNT_MISMATCH"),
        ]
        for number, (base, change, code) in enumerate(flaws):
            plan = base()
            change(plan)
            with self.subTest(number=number, code=code):
                report = self.review(plan)
                self.assertEqual(required(report), {code})
                self.assertEqual((report["verdict"], report["supports"]), ("FAIL", "description"))

    def test_a_single_run_has_nothing_to_depend_on(self) -> None:
        plan = plans.sweep()
        plan["repeats"] |= {"seeds": "shared", "independent": False}
        self.assertEqual(self.review(plan)["verdict"], "PASS")

    def test_adjusted_designs_are_accepted(self) -> None:
        plan = plans.sampled()
        plan["stopping"] |= {
            "kind": "sequential",
            "interim_looks": 2,
            "outcome_dependent": True,
            "adjustment": "alpha spending, stated in the rule",
        }
        plan["contrasts"] = 2
        plan["multiplicity"] |= {"family_size": 2, "correction": "holm"}
        plan["size"] |= {"basis": "precision", "target_half_width": "0.5"}
        report = self.review(plan)
        self.assertEqual((report["verdict"], report["comparisons"]), ("PASS", 2))

    def test_unregistered_plan_is_unknown(self) -> None:
        plan = plans.sampled()
        report = review(plan)
        self.assertEqual(
            (report["verdict"], required(report)), ("UNKNOWN", {"DESIGN_UNREGISTERED"})
        )
        # A record of another version does not register this one.
        report = review(plan, [plans.record(plans.successor())])
        self.assertEqual(report["verdict"], "UNKNOWN")

    def test_confirmation_after_the_result(self) -> None:
        self.assertEqual(self.review(plans.sampled(), plans.SCORED)["verdict"], "PASS")
        for scored in (plans.REGISTERED, "2026-01-01T00:00:00Z"):
            report = self.review(plans.sampled(), scored)
            self.assertEqual(required(report), {"DESIGN_POST_HOC"})

    def test_holdout_scored_under_another_plan(self) -> None:
        plan, other = plans.sampled(), plans.sampled() | {"study": "synthetic-pilot"}
        records = [plans.record(plan), plans.record(other)]
        self.assertEqual(review(plan, records)["verdict"], "PASS")
        records[1] = plans.record(other, plans.SCORED)
        self.assertEqual(required(review(plan, records)), {"DESIGN_HOLDOUT_REUSED"})

    def test_scored_predecessor_blocks_confirmation_even_without_holdouts(self) -> None:
        before, after, records = plans.scored_lineage()
        report = review(after, records)
        self.assertEqual((report["verdict"], report["supports"]), ("FAIL", "description"))
        self.assertEqual(required(report), {"DESIGN_AMENDED_AFTER_RESULT"})
        self.assertEqual(required(amend(before, after, records)), required(report))
        self.assertFalse(checklist(after, records)["ready_for_owner"])
        self.assertEqual(report, review(after, list(reversed(records))))

    def test_an_amendment_needs_the_exact_predecessor_record(self) -> None:
        _, after, records = plans.scored_lineage()
        report = review(after, records[1:])
        self.assertEqual(
            (report["verdict"], required(report)), ("UNKNOWN", {"DESIGN_PREDECESSOR_UNREGISTERED"})
        )
        stale = records[0] | {"plan_digest": "sha256:" + "0" * 64, "first_result_at": None}
        self.assertEqual(
            required(review(after, [stale, records[1]])), {"DESIGN_PREDECESSOR_MISMATCH"}
        )

    def test_interim_access_before_a_formal_result_blocks_confirmation(self) -> None:
        before, after, records = plans.scored_lineage()
        records[0]["first_outcome_access_at"] = plans.SCORED
        records[0]["first_result_at"] = "2026-02-01T00:00:00Z"
        for report in (review(after, records), amend(before, after, records)):
            self.assertEqual(report["verdict"], "FAIL")
            self.assertIn("DESIGN_AMENDED_AFTER_RESULT", required(report))

    def test_amendment_registered_before_the_first_result_can_confirm(self) -> None:
        _, after, records = plans.scored_lineage()
        records[1]["registered_at"] = "2026-01-08T00:00:00Z"
        report = review(after, records)
        self.assertEqual((report["verdict"], report["supports"]), ("PASS", "confirmation"))
        self.assertTrue(checklist(after, records)["ready_for_owner"])

    def test_classes_other_than_confirmation(self) -> None:
        for name, supports in (("exploratory", "exploration"), ("retrospective", "description")):
            plan = plans.sampled() | {"class": name, "controls": []}
            plan["exposure"]["data"] = "scored"
            report = review(plan)
            self.assertEqual((report["verdict"], report["supports"]), ("PASS", supports))
            self.assertLessEqual({"DESIGN_POST_HOC", "DESIGN_UNREGISTERED"}, advisory(report))
        plan = plans.sampled() | {"class": "replication", "replicates": "sha256:" + "1" * 64}
        self.assertEqual(self.review(plan)["supports"], "confirmation")

    def test_partly_seen_data_is_disclosed(self) -> None:
        plan = plans.sampled()
        plan["exposure"]["data"] = "partly_scored"
        report = self.review(plan)
        self.assertEqual((report["verdict"], advisory(report)), ("PASS", {"DESIGN_PARTLY_EXPOSED"}))

    def test_observational_design_identifies_no_cause(self) -> None:
        plan = plans.sampled()
        self.assertIs(self.review(plan)["causal_effect_identified"], True)
        plan["allocation"]["method"] = "observational"
        self.assertIs(self.review(plan)["causal_effect_identified"], False)

    def test_checklist_never_starts_a_run(self) -> None:
        plan = plans.sampled()
        ready = checklist(plan, [plans.record(plan)])
        self.assertEqual((ready["ready_for_owner"], ready["dispatches"]), (True, False))
        self.assertEqual({i["state"] for i in ready["items"] if i["by"] == "person"}, {"OPEN"})
        self.assertIs(checklist(plan)["ready_for_owner"], False)
        plan["cases"]["planned_cases"] = 1
        blocked = checklist(plan)
        self.assertIsNone(blocked["ledger_digest"])
        self.assertEqual([i["state"] for i in blocked["items"][:2]], ["BLOCKED", "BLOCKED"])


class AmendmentTest(oc_testing.Case):
    def check(self, after: Plan, scored: str | None = None, *codes: str) -> dict[str, Any]:
        before = plans.sampled()
        report = amend(before, after, [plans.record(before, scored)])
        self.assertEqual(required(report), set(codes))
        return report

    def test_declared_successor(self) -> None:
        report = self.check(plans.successor())
        self.assertEqual((report["verdict"], report["changed"]), ("PASS", ["stopping"]))
        self.assertEqual(self.check(plans.sampled())["changed"], [])

    def test_registered_plan_edited_in_place(self) -> None:
        after = plans.successor() | {"version": 1, "supersedes": None}
        self.check(
            after,
            None,
            "DESIGN_VERSION_NOT_INCREASED",
            "DESIGN_PREDECESSOR_MISMATCH",
            "DESIGN_CHANGE_UNDECLARED",
        )
        # Before registration a draft may change freely, but the missing record is named.
        report = amend(plans.sampled(), after)
        self.assertEqual((report["verdict"], advisory(report)), ("PASS", {"DESIGN_UNREGISTERED"}))

    def test_undeclared_and_overdeclared_changes(self) -> None:
        after = plans.successor()
        after["question"] = "Another question?"
        self.check(after, None, "DESIGN_CHANGE_UNDECLARED")

    def test_rule_commitments_are_part_of_the_amendment(self) -> None:
        after = plans.successor() | {"analysis_rules": {"H1": "sha256:" + "1" * 64}}
        self.check(after, None, "DESIGN_CHANGE_UNDECLARED")
        after["supersedes"]["changes"].append("analysis_rules")
        self.assertEqual(self.check(after)["changed"], ["analysis_rules", "stopping"])
        after = plans.successor()
        after["supersedes"]["changes"].append("question")
        self.check(after, None, "DESIGN_CHANGE_UNDECLARED")

    def test_wrong_predecessor(self) -> None:
        after = plans.successor()
        after["supersedes"]["digest"] = "sha256:" + "0" * 64
        self.check(after, None, "DESIGN_PREDECESSOR_MISMATCH")
        self.check(plans.successor() | {"version": 3}, None, "DESIGN_VERSION_NOT_INCREASED")
        self.check(
            plans.successor() | {"study": "other"},
            None,
            "DESIGN_STUDY_MISMATCH",
            "DESIGN_CHANGE_UNDECLARED",
        )

    def test_amendment_after_the_result(self) -> None:
        self.check(plans.successor(), plans.SCORED, "DESIGN_AMENDED_AFTER_RESULT")
        after = plans.successor() | {"class": "exploratory"}
        after["supersedes"]["changes"].append("class")
        self.check(after, plans.SCORED)


class ProtocolTest(oc_testing.Case):
    PATH = f"methodology/{archive.STUDY}/protocol/v1.json"

    def document(self, **changes: Any) -> bytes:
        rest = {
            "stopping_rule": "every toss once",
            "multiplicity": "one hypothesis",
            "missingness": {},
            "exclusions": [],
            "unit": {"experimental": "toss", "paired": None},
            "controls": [{"name": "biased", "kind": "negative"}],
        }
        return archive.pretty(archive.protocol() | rest | changes)

    def test_projection(self) -> None:
        data = self.document()
        view = read_protocol(data, self.PATH)
        self.assertEqual(view["digest"], "sha256:" + archive.sha(data))
        self.assertEqual((view["class"], view["verdict"]), ("confirmatory", "PASS"))
        self.assertEqual(
            view["prose_only"], ["stopping_rule", "multiplicity", "unit", "seed_derivation"]
        )
        self.assertEqual(view["controls"], {"positive": 0, "negative": 1, "oracle": 0})

    def test_a_prose_rule_is_not_guessed(self) -> None:
        inclusion = archive.protocol()["inclusion"] | {"planned_cases": 7}
        data = self.document(inclusion=inclusion)
        view = read_protocol(data, self.PATH)
        self.assertEqual((view["verdict"], required(view)), ("UNKNOWN", {"DESIGN_PROSE_ONLY"}))
        grid = {
            "factors": [
                {
                    "name": "toss",
                    "levels": None,
                    "range": {"from": 1, "to": 8, "step": 1},
                    "digits": 0,
                }
            ],
            "constraints": [{"factor": "toss", "relation": "lt", "other": 8}],
            "case_id": "t{toss}",
            "pair_id": None,
            "split": "evaluation",
            "negative_control": False,
        }
        self.assertEqual(protocol_ledger(data, self.PATH, [grid])["count"], 7)
        grid["constraints"] = []
        self.assertReason("DESIGN_CASE_COUNT_MISMATCH", protocol_ledger, data, self.PATH, [grid])

    def test_listed_cases(self) -> None:
        inclusion = {
            "kind": "fixed_cases",
            "grid": None,
            "planned_cases": 2,
            "cases": [{"case_id": "A"}, {"case_id": "B", "pair_id": "p"}],
        }
        ledger = protocol_ledger(self.document(inclusion=inclusion), self.PATH)
        self.assertEqual([case["pair_id"] for case in ledger["cases"]], [None, "p"])

    def test_faults(self) -> None:
        sample = archive.protocol()["inclusion"] | {"kind": "sample"}
        for changes, code in (
            ({"status": "draft"}, "DESIGN_UNREGISTERED"),
            ({"version": 2}, "DESIGN_PREDECESSOR_MISMATCH"),
            ({"inclusion": sample}, "DESIGN_UNCERTAINTY_MISMATCH"),
            ({"class": "independent_replication"}, "DESIGN_REPLICATION_TARGET_MISSING"),
        ):
            view = read_protocol(self.document(**changes), self.PATH)
            self.assertEqual((view["verdict"], required(view)), ("FAIL", {code}))
        for changes in ({"inclusion": {}}, {"precision": None}, {"controls": [1]}):
            data = self.document(**changes)
            self.assertReason("DESIGN_PROTOCOL_INVALID", read_protocol, data, self.PATH)

    def test_versions(self) -> None:
        first = self.document()
        declared = {"version": 1, "sha256": archive.sha(first), "reason": "x", "changes": ["unit"]}
        second = self.document(version=2, supersedes=declared)
        before = read_protocol(first, self.PATH)
        after = read_protocol(second, self.PATH.replace("v1", "v2"))
        self.assertEqual(compare_protocols(before, after).verdict, "PASS")
        self.assertEqual(compare_protocols(before, before).verdict, "PASS")
        edited = read_protocol(self.document(stopping_rule="stop when it looks good"), self.PATH)
        self.assertEqual(
            compare_protocols(before, edited).codes,
            ("DESIGN_PREDECESSOR_MISMATCH", "DESIGN_VERSION_NOT_INCREASED"),
        )
        self.assertIn(
            "DESIGN_STUDY_MISMATCH", compare_protocols(before, after | {"study": "other"}).codes
        )


class CommandTest(oc_testing.Case):
    def test_fixture_matches_its_generator(self) -> None:
        self.assertEqual(oc_testing.read_tree(plans.FIXTURE), plans.fixture())

    def run_design(self, *argv: str) -> tuple[int, Any]:
        paths = [str(plans.FIXTURE / arg) if arg.endswith(".json") else arg for arg in argv]
        return oc_testing.run_cli("design", *paths)

    def test_commands(self) -> None:
        records = ("--registrations", "registrations.json")
        code, report = self.run_design("review", "sampled.json", *records)
        self.assertEqual((code, report["plan_digest"]), (0, plan_digest(plans.sampled())))
        self.assertEqual(self.run_design("review", "sampled.json", *records)[1], report)
        self.assertEqual(self.run_design("review", "sampled.json")[0], 4)
        self.assertEqual(self.run_design("diff", "sampled.json", "sampled-v2.json")[0], 0)
        self.assertEqual(self.run_design("checklist", "sweep.json", *records)[0], 0)
        self.assertEqual(self.run_design("checklist", "sweep.json")[0], 4)

    def test_accounting(self) -> None:
        code, ledger = self.run_design("cases", "sweep.json")
        self.assertEqual(code, 0)
        path = self.tempdir() / "ledger"
        path.write_text(json.dumps(ledger))
        self.assertEqual(self.run_design("account", str(path), "outcomes-complete.json")[0], 0)
        code, report = self.run_design("account", str(path), "outcomes-subgrid.json")
        self.assertEqual((code, report["counts"]["unrecorded"]), (3, 92))

    def test_registered_lineage_commands_agree(self) -> None:
        evidence = ("--registrations", "scored-registrations.json")
        for action, expected in (("review", 3), ("checklist", 4), ("diff", 3)):
            before = ("scored-plan.json",) if action == "diff" else ()
            args = (action, *before, "scored-amendment.json", *evidence)
            code, report = self.run_design(*args)
            self.assertEqual(code, expected)
            self.assertEqual((code, report), self.run_design(*args))
            if action == "checklist":
                self.assertFalse(report["ready_for_owner"])
                self.assertIn("DESIGN_AMENDED_AFTER_RESULT", report["items"][0]["codes"])
            else:
                self.assertIn("DESIGN_AMENDED_AFTER_RESULT", required(report))

    def test_malformed_recorded_attempt_returns_a_reason_code(self) -> None:
        planned, recorded = self.tempdir() / "planned.json", self.tempdir() / "ledger.jsonl"
        planned.write_text(json.dumps(case_ledger(plans.sweep())))
        row = {"case_id": "w30-n3-h00", "status": "completed", "output_sha256": "a" * 64}
        for change in ({}, {"attempt": None}, {"attempt": True}, {"attempt": 0}):
            recorded.write_bytes(archive.jsonl([row | change]))
            code, report = self.run_design("account", str(planned), str(recorded))
            self.assertEqual((code, report["error"]["code"]), (3, "DESIGN_OUTCOME_INVALID"))

    def test_recorded_ledger_that_was_cut_off(self) -> None:
        coin = plans.sweep()
        grid = coin["cases"]["grids"][0] | {"constraints": [], "case_id": "t{toss}"}
        span = {"from": 1, "to": 8, "step": 1}
        grid["factors"] = [{"name": "toss", "levels": None, "range": span, "digits": 0}]
        coin["cases"] |= {"grids": [grid], "planned_cases": 8}
        planned, recorded = self.tempdir() / "planned", self.tempdir() / "ledger.jsonl"
        planned.write_text(json.dumps(case_ledger(coin)))
        rows = archive.jsonl(archive.ledger_rows())
        recorded.write_bytes(rows)
        self.assertEqual(self.run_design("account", str(planned), str(recorded))[0], 0)
        # The last row still parses, but its writer was stopped.
        recorded.write_bytes(rows[:-1])
        code, report = self.run_design("account", str(planned), str(recorded))
        self.assertEqual((code, required(report)), (3, {"MANIFEST_LEDGER_INTERRUPTED"}))

    def test_protocol_command(self) -> None:
        root, path = self.tempdir(), ProtocolTest.PATH
        data = ProtocolTest().document()
        oc_testing.write_tree(root, {path: data})
        code, view = oc_testing.run_cli("design", "protocol", str(root), path)
        self.assertEqual((code, view), (0, read_protocol(data, path)))
