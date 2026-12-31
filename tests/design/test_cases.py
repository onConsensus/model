"""Case identifiers, planned ledgers and accounting."""

from __future__ import annotations

import copy
from typing import Any

import oc_testing
from design import plans
from oc.design.cases import account, case_ledger, check_ledger, expand, planned_cases


class CaseLedgerTest(oc_testing.Case):
    def test_constrained_grid(self) -> None:
        ledger = case_ledger(plans.sweep())
        names = [case["case_id"] for case in ledger["cases"]]
        self.assertEqual((len(names), names[0], names[-1]), (122, "w30-n3-h00", "w31-n4-h30"))
        self.assertNotIn("w30-n3-h30", names)
        self.assertEqual(ledger, case_ledger(plans.sweep()))

    def test_negative_controls_are_planned_cases(self) -> None:
        ledger = case_ledger(plans.sampled())
        self.assertEqual((ledger["count"], ledger["negative_controls"]), (41, 1))
        self.assertEqual(ledger["cases"][-1]["case_id"], "control-one-one")

    def test_frozen_ledger(self) -> None:
        ledger = case_ledger(plans.sweep())
        self.assertEqual(check_ledger(ledger), ledger)
        ledger["cases"][3]["split"] = "development"
        self.assertReason("DESIGN_LEDGER_MISMATCH", check_ledger, ledger)

    def test_a_smaller_grid_is_not_the_plan(self) -> None:
        plan = plans.sweep()
        plan["cases"]["grids"][0]["factors"][0]["levels"] = [30]
        self.assertReason("DESIGN_CASE_COUNT_MISMATCH", case_ledger, plan)

    def test_repeated_case(self) -> None:
        plan = plans.sweep()
        plan["cases"]["grids"] *= 2
        plan["cases"]["planned_cases"] = 244
        self.assertReason("DESIGN_CASE_DUPLICATE", case_ledger, plan)

    def test_pair_across_two_splits(self) -> None:
        plan = plans.sampled()
        extra = copy.deepcopy(plan["cases"]["listed"][0])
        extra |= {"case_id": "tuning", "pair_id": "d07", "split": "development"}
        plan["cases"]["listed"].append(extra)
        plan["cases"]["planned_cases"] = 42
        self.assertReason("DESIGN_SPLIT_LEAK", case_ledger, plan)

    def test_invalid_grids(self) -> None:
        def grid(**changes: Any) -> dict[str, Any]:
            return copy.deepcopy(plans.sweep()["cases"]["grids"][0]) | changes

        lanes = grid()["factors"][1]
        empty = {"from": 2, "to": 1, "step": 1}
        huge = {"from": 0, "to": 2_000_000, "step": 1}
        relation = {"factor": "step", "relation": "lt"}
        for bad in (
            grid(case_id="{unknown}"),
            grid(case_id="has space {load}"),
            grid(factors=[lanes, lanes]),
            grid(factors=[lanes | {"levels": None}]),
            grid(factors=[lanes | {"range": empty}]),
            grid(factors=[lanes | {"levels": None, "range": empty}]),
            grid(factors=[lanes | {"levels": None, "range": huge}]),
            grid(constraints=[relation | {"other": "text"}]),
            grid(constraints=[relation | {"factor": "unknown", "other": 1}]),
        ):
            self.assertReason("DESIGN_GRID_INVALID", expand, bad)
        self.assertReason("DESIGN_CASE_COUNT_MISMATCH", planned_cases, [], [], 1)

    def test_every_relation(self) -> None:
        grid = copy.deepcopy(plans.sweep()["cases"]["grids"][0])
        # 4 combinations of load and lanes for each of the 31 steps.
        for relation, steps in (
            ("lt", 5),
            ("le", 6),
            ("gt", 25),
            ("ge", 26),
            ("eq", 1),
            ("ne", 30),
        ):
            grid["constraints"] = [{"factor": "step", "relation": relation, "other": 5}]
            self.assertEqual(len(expand(grid)), 4 * steps, relation)


class AccountingTest(oc_testing.Case):
    def setUp(self) -> None:
        self.ledger = case_ledger(plans.sweep())
        self.rows = plans.outcomes(plans.sweep())

    def codes(self, report: dict[str, Any]) -> set[str]:
        return {item["code"] for item in report["findings"] if item["code"]}

    def test_complete_sweep(self) -> None:
        report = account(self.ledger, self.rows)
        self.assertEqual((report["verdict"], report["sweep_complete"]), ("PASS", True))
        self.assertEqual(report["counts"], {"completed": 122})
        self.assertEqual(report, account(self.ledger, list(reversed(self.rows))))

    def test_a_subgrid_cannot_complete_the_sweep(self) -> None:
        report = account(self.ledger, self.rows[:30])
        self.assertEqual((report["verdict"], report["sweep_complete"]), ("FAIL", False))
        self.assertEqual(report["counts"], {"completed": 30, "unrecorded": 92})
        self.assertEqual(report["denominators"]["planned"], 122)
        self.assertEqual(len(report["unrecorded"]), 92)

    def test_every_state_is_kept(self) -> None:
        states = ("censored", "zero_response", "inconclusive", "failed", "skipped", "missing")
        for row, state in zip(self.rows, states, strict=False):
            row |= {"state": state, "reason": "invented"}
        report = account(self.ledger, self.rows)
        self.assertEqual(report["counts"], {"completed": 116} | dict.fromkeys(states, 1))
        self.assertEqual(
            report["denominators"], {"planned": 122, "attempted": 120, "with_output": 119}
        )
        self.assertEqual(
            self.codes(report),
            {
                "DESIGN_CASE_FAILED",
                "DESIGN_CASE_SKIPPED",
                "DESIGN_CASE_MISSING",
                "DESIGN_CASE_INCONCLUSIVE",
            },
        )

    def test_results_that_are_not_successes_still_complete_a_sweep(self) -> None:
        self.rows[0]["state"], self.rows[1]["state"] = "zero_response", "inconclusive"
        report = account(self.ledger, self.rows)
        self.assertEqual((report["verdict"], report["sweep_complete"]), ("PASS", True))

    def test_unexplained_failure(self) -> None:
        self.rows[0]["state"] = "skipped"
        report = account(self.ledger, self.rows)
        self.assertEqual(self.codes(report), {"DESIGN_CASE_SKIPPED", "DESIGN_REASON_MISSING"})

    def test_unplanned_case(self) -> None:
        self.rows.append(self.rows[0] | {"case_id": "w99-n9-h00"})
        report = account(self.ledger, self.rows)
        self.assertEqual(report["unplanned"], ["w99-n9-h00"])
        self.assertEqual(self.codes(report), {"DESIGN_CASE_UNPLANNED"})
        self.assertEqual(report["denominators"]["with_output"], 122)

    def test_attempts(self) -> None:
        self.rows.append(self.rows[0] | {"attempt": 2})
        report = account(self.ledger, self.rows)
        self.assertEqual(self.codes(report), {"DESIGN_CASE_DUPLICATE", "DESIGN_CASE_RETRIED"})
        self.assertFalse(report["sweep_complete"])
        self.rows[0] |= {"state": "failed", "reason": "runner lost"}
        report = account(self.ledger, self.rows)
        self.assertEqual((report["verdict"], report["retried"]), ("PASS", ["w30-n3-h00"]))
        self.assertEqual(report["attempt_counts"], {"completed": 122, "failed": 1})
        self.assertEqual(self.codes(report), {"DESIGN_CASE_RETRIED"})
        self.rows.append(self.rows[1])
        report = account(self.ledger, self.rows)
        self.assertEqual(report["duplicates"], [self.rows[1]["case_id"]])
