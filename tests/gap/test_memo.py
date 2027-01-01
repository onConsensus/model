import dataclasses
import unittest
from typing import Any

from gap.bundles import (
    NOW,
    ROOT,
    build,
    failure,
    mixed,
    name,
    observations,
    option,
    plan,
    result,
)  # fmt: skip
from oc.core.canonical import digest_object, pretty
from oc.core.errors import Reason
from oc.core.interfaces import HumanDecision
from oc.gap.analysis import analyse, seal
from oc.gap.comparison import measure
from oc.gap.memo import SCOPE, approved_option, recorded_scope, scope_subject, write_memo
from oc.gap.reasons import GapReason as R
from oc.qualification.documents import seal as seal_qualification
from oc_testing import Case, read_tree, run_cli
from qualification.bundles import Reviews, components


def verdict(outcome: str = "BELOW_CRITERIA") -> dict[str, Any]:
    return seal_qualification(
        "verdict",
        {
            "schema_version": "1.0", "freeze_digest": name("freeze"), "report_digest": None,
            "baseline_report_digest": None, "custody_digest": None, "as_of": NOW,
            "outcome": outcome, "checks": [], "metrics": None,
            "resources": {"candidate": None, "baseline": None}, "limitations": [],
            "needs_owner_decision": True, "grants_qualification": False,
            "grants_publication": False,
        },
    )  # fmt: skip


class Memo(Case):
    def setUp(self) -> None:
        self.analysis = analyse(mixed())

    def memo(self, *options: dict[str, Any], review: Any = None, **changes: Any) -> dict[str, Any]:
        reviews = changes.pop("reviews", None)
        memo = write_memo(
            self.analysis,
            plan(self.analysis, list(options), **changes),
            NOW,
            review,
            reviews=reviews,
        )
        self.assertEqual(memo["decision"], "PENDING_OWNER_DECISION")
        self.assertIsNone(memo["approved_scope"])
        kinds = {item["kind"]: item["outcome"] for item in memo["options"]}
        self.assertEqual((kinds["keep_local"], kinds["stop"]), ("AVAILABLE", "AVAILABLE"))
        self.assertIn("private_storage", kinds)
        return memo

    def codes(self, memo: dict[str, Any], kind: str) -> tuple[str, list[str]]:
        row = next(item for item in memo["options"] if item["kind"] == kind)
        return row["outcome"], [c for item in row["checks"] for c in item["reason_codes"]]

    def assertStopped(self, memo: dict[str, Any], kind: str, outcome: str, *codes: R) -> None:
        self.assertEqual(self.codes(memo, kind), (outcome, list(codes)))
        self.assertNotEqual(memo["recommendation"], "PROPOSE_OPTION")
        self.assertIsNone(memo["proposed_option_id"])

    def test_committed_fixtures(self) -> None:
        self.assertEqual(read_tree(ROOT), build())

    def test_a_retrieval_fault_goes_to_retrieval_work(self) -> None:
        memo = self.memo(option("retrieval_improvement"))
        self.assertEqual(memo["next_step"], "retrieval_improvement")
        self.assertEqual(memo["proposed_option_id"], "retrieval-improvement")
        # 100 + 6 * 10 USD and 600 minutes for 1 USD each; half of 600 tasks more
        row = memo["options"][-1]
        self.assertEqual((row["cash_microusd"], row["total_microusd"]), (160_000_000, 760_000_000))
        self.assertEqual(row["cost_per_additional_task_microusd"], 2_533_334)
        self.assertGreater(row["cost_per_additional_task_high_microusd"], 2_533_334)
        for kind in ("workflow_change", "model_adaptation"):
            wrong = self.memo(option(kind, stages=["retrieval"]))
            self.assertIn(R.GAP_WRONG_REPAIR, self.codes(wrong, kind)[1])

    def adaptation(self, **changes: Any) -> list[dict[str, Any]]:
        cheaper = [option("workflow_change", result=result(15, 15))]
        cheaper.append(option("runtime_upgrade", result=result(15, 15)))
        return [*cheaper, option("model_adaptation", **changes)]

    def qualified(self) -> dict[str, Any]:
        """Invent a #30-compatible receipt and distinct human decisions for these tests."""
        frozen = {
            "schema_version": "1.0", "candidate_id": "invented",
            "frozen_on": "2026-01-19T00:00:00Z", "readiness_digest": name("readiness"),
            "components": components() | {
                "system": name("baseline system"), "policy": name("active policy"),
                "protocol": name("profile"),
            },
            "sealed_suite_digest": name("invented suite"), "implementers": ["implementer-one"],
        }  # fmt: skip
        frozen["freeze_digest"] = digest_object("qualification_freeze", frozen)
        claimed = verdict("PROPOSE_SUPERVISED_USE")
        body = {key: val for key, val in claimed.items() if key != "verdict_digest"}
        body |= {
            "freeze_digest": frozen["freeze_digest"], "as_of": "2026-01-20T11:00:00Z",
            "report_digest": name("aggregate report"), "baseline_report_digest": name("lookup"),
            "custody_digest": name("custody"), "run_digest": name("completed run"),
            "checks": [
                {"check": check, "scope": "overall", "outcome": "PASS", "reason_codes": []}
                for check in ("candidate.unchanged", "run.authorized", "run.receipt", "result",
                              "leakage", "criteria.critical_violations")
            ],
        }  # fmt: skip
        review = body | {"verdict_digest": digest_object("qualification_verdict", body)}
        binding = {
            "freeze": frozen, "freeze_digest": frozen["freeze_digest"],
            "system_digest": name("baseline system"), "verdict_digest": review["verdict_digest"],
            "run_digest": review["run_digest"], "expires": "2026-02-19T00:00:00Z",
        }  # fmt: skip
        reviews = Reviews()
        reviews.add("qualification_result", review["run_digest"], "evaluator-one", "verifier")
        reviews.add("supervised_use", review["verdict_digest"], "owner-one", "release_owner")
        reviews.held[-1] = dataclasses.replace(reviews.held[-1], decided_at="2026-01-20T11:30:00Z")
        return {"review": review, "qualification": binding, "reviews": reviews}

    def test_adaptation_needs_everything(self) -> None:
        scope = self.qualified()
        memo = self.memo(*self.adaptation(), **scope)
        self.assertEqual(memo["proposed_option_id"], "model-adaptation")
        self.assertEqual(memo["expires"], scope["qualification"]["expires"])
        for code, changes in (
            (R.GAP_BASELINE_MISSING, {"result": None}),
            (R.GAP_BASELINE_MISSING, {"result": result(basis="SIMULATED")}),
            (R.GAP_BASELINE_MISSING, {"result": result(basis="ESTIMATED")}),
            (R.GAP_BASELINE_MISSING, {"result": result(comparison_digest=None)}),
            (R.GAP_RIGHTS_UNKNOWN, {"rights": []}),
        ):
            memo = self.memo(*self.adaptation(**changes), **scope)
            extra = (R.GAP_CONTROLS_MISSING,) if changes.get("rights") == [] else ()
            self.assertStopped(memo, "model_adaptation", "BLOCKED", code, *extra)
        for found in (
            None,
            verdict("PENDING"),
            verdict("BLOCKED"),
            verdict("BELOW_CRITERIA"),
            verdict("PROPOSE_SUPERVISED_USE"),
        ):
            memo = self.memo(*self.adaptation(), review=found)
            self.assertStopped(memo, "model_adaptation", "BLOCKED", R.GAP_NOT_QUALIFIED)

    def test_unrelated_or_stale_qualification_cannot_justify_spending(self) -> None:
        scope = self.qualified()
        binding = scope["qualification"]
        for change in (
            {"system_digest": name("another system")},
            {"run_digest": name("another run")},
            {"expires": NOW},
        ):
            memo = self.memo(*self.adaptation(), **(scope | {"qualification": binding | change}))
            self.assertStopped(memo, "model_adaptation", "BLOCKED", R.GAP_NOT_QUALIFIED)
        memo = self.memo(*self.adaptation(), **(scope | {"reviews": None}))
        self.assertStopped(memo, "model_adaptation", "BLOCKED", R.GAP_NOT_QUALIFIED)
        old = {key: value for key, value in binding.items() if key != "freeze"}
        memo = self.memo(*self.adaptation(), **(scope | {"qualification": old}))
        self.assertStopped(memo, "model_adaptation", "BLOCKED", R.GAP_NOT_QUALIFIED)

    def test_qualification_requires_an_independent_verifier_after_freeze(self) -> None:
        for change in (
            {"identity_ref": "implementer-one"},
            {"decided_at": "2026-01-18T00:00:00Z"},
            {"expires": NOW},
        ):
            scope = self.qualified()
            scope["reviews"].held[0] = dataclasses.replace(scope["reviews"].held[0], **change)
            memo = self.memo(*self.adaptation(), **scope)
            self.assertStopped(memo, "model_adaptation", "BLOCKED", R.GAP_NOT_QUALIFIED)

    def test_qualification_checks_the_whole_verdict(self) -> None:
        scope = self.qualified()
        review = {key: val for key, val in scope["review"].items() if key != "verdict_digest"}
        review["baseline_metrics"] = "not-aggregate-rates"
        review["verdict_digest"] = digest_object("qualification_verdict", review)
        self.assertReason(
            Reason.SCHEMA_INVALID,
            self.memo,
            *self.adaptation(),
            **(scope | {"review": review}),
        )

    def test_rights_are_separate_for_every_use(self) -> None:
        def right(action: str, answer: str = "ALLOW", digest: str | None = "x") -> dict[str, Any]:
            return {
                "action": action, "result": answer, "decision_digest": digest and name(digest)
            }  # fmt: skip

        store = right("store")
        for rights, code in (
            ([store], R.GAP_RIGHTS_UNKNOWN),
            ([store, right("index"), right("embed")], R.GAP_RIGHTS_UNKNOWN),
            ([store, right("train", "UNKNOWN")], R.GAP_RIGHTS_UNKNOWN),
            ([store, right("train", digest=None)], R.GAP_RIGHTS_UNKNOWN),
            ([store, right("train", "DENY")], R.GAP_RIGHTS_DENIED),
            ([store, right("train"), right("train", "DENY")], R.GAP_RIGHTS_DENIED),
            ([store, right("train"), right("embed", "UNKNOWN")], R.GAP_RIGHTS_UNKNOWN),
        ):
            memo = self.memo(*self.adaptation(rights=rights), **self.qualified())
            self.assertStopped(memo, "model_adaptation", "BLOCKED", code)

    def test_cheaper_repairs_come_first(self) -> None:
        whole = self.adaptation()
        unmeasured = [option("workflow_change", result=result(basis="SIMULATED")), *whole[1:]]
        for options in (whole[1:], unmeasured):  # left out, or listed without a measurement
            memo = self.memo(*options, review=verdict())
            self.assertIn(R.GAP_CHEAPER_UNTRIED, self.codes(memo, "model_adaptation")[1])
            self.assertIn(R.GAP_CHEAPER_UNTRIED, self.codes(memo, "runtime_upgrade")[1])

    def test_zero_budget(self) -> None:
        memo = self.memo(option("retrieval_improvement"), budget_microusd=0)
        self.assertStopped(memo, "retrieval_improvement", "BLOCKED", R.GAP_OVER_BUDGET)
        self.assertEqual(memo["recommendation"], "KEEP_LOCAL")
        free = option("retrieval_improvement", one_time_microusd=0, monthly_microusd=0)
        self.assertEqual(self.memo(free, budget_microusd=0)["recommendation"], "PROPOSE_OPTION")

    def test_negative_business_case(self) -> None:
        memo = self.memo(
            option("retrieval_improvement"), value_per_verified_task_microusd=2_533_333
        )
        self.assertStopped(memo, "retrieval_improvement", "BLOCKED", R.GAP_NEGATIVE_CASE)
        self.assertEqual(memo["recommendation"], "STOP")
        for after in (15, 14):
            memo = self.memo(option("retrieval_improvement", result=result(15, after)))
            self.assertStopped(memo, "retrieval_improvement", "BLOCKED", R.GAP_NO_GAIN)
            self.assertEqual(memo["recommendation"], "STOP")
        # One option that is merely unfinished is a reason to wait, not to stop
        pending = option("parser_repair", result=None)
        lost = option("retrieval_improvement", result=result(15, 15))
        self.assertEqual(self.memo(lost, pending)["recommendation"], "KEEP_LOCAL")
        no_tasks = self.memo(option("retrieval_improvement"), tasks_per_month=0)
        self.assertStopped(no_tasks, "retrieval_improvement", "BLOCKED", R.GAP_NO_GAIN)

    def test_unknown_evidence_stays_pending(self) -> None:
        for code, changes, terms in (
            (R.GAP_NOT_MEASURED, {"result": None}, {}),
            (R.GAP_COST_UNKNOWN, {"person_minutes": None}, {}),
            (R.GAP_COST_UNKNOWN, {}, {"minute_microusd": None}),
            (R.GAP_VALUE_UNKNOWN, {}, {"value_per_verified_task_microusd": None}),
            (R.GAP_NO_COUNTEREVIDENCE, {"counterevidence": []}, {}),
            (R.GAP_ROLLBACK_OWNER_MISSING, {"rollback_owner_ref": None}, {}),
            # Pays at the observed gain, but not at the low end of it
            (R.GAP_GAIN_UNCERTAIN, {}, {"value_per_verified_task_microusd": 2_533_334}),
        ):
            with self.subTest(code=code):
                memo = self.memo(option("retrieval_improvement", **changes), **terms)
                self.assertStopped(memo, "retrieval_improvement", "PENDING", code)
        for missing in ("one_time_microusd", "monthly_microusd"):
            memo = self.memo(option("retrieval_improvement", **{missing: None}))
            self.assertEqual(self.codes(memo, "retrieval_improvement")[0], "PENDING")
        small = self.memo(
            option("retrieval_improvement", result=result(15, 18)),
            value_per_verified_task_microusd=100_000_000,
        )
        gain = next(i for i in small["options"][-1]["checks"] if i["check"] == "gain")
        self.assertEqual(gain["reason_codes"], [R.GAP_GAIN_UNCERTAIN])
        self.assertEqual(small["recommendation"], "KEEP_LOCAL")

    def test_simulated_or_single_failures_are_no_gap(self) -> None:
        self.analysis = analyse(mixed() | {"basis": "SIMULATED"})
        memo = self.memo(option("retrieval_improvement"))
        self.assertStopped(memo, "retrieval_improvement", "PENDING", R.GAP_NOT_MEASURED)
        self.analysis = analyse(mixed())
        memo = self.memo(option("parser_repair"))
        self.assertStopped(memo, "parser_repair", "BLOCKED", R.GAP_NO_SUCH_GAP)

    def test_without_evidence_nothing_is_justified(self) -> None:
        self.analysis = analyse(observations([], cases=0))
        memo = self.memo()
        self.assertEqual(memo["recommendation"], "KEEP_LOCAL")
        self.assertEqual(memo["reason_codes"], [R.GAP_NO_EVIDENCE])
        self.assertEqual(memo["next_step"], "collect_evidence")
        self.analysis = analyse(observations([failure(1, None, ("parsing",))]))
        self.assertEqual(self.memo()["next_step"], "attribute_failures")

    def test_private_storage(self) -> None:
        memo = self.memo(option("private_storage"))
        self.assertEqual(self.codes(memo, "private_storage"), ("AVAILABLE", []))
        self.assertEqual(memo["recommendation"], "KEEP_LOCAL")  # never recommended by itself
        for change, outcome, code in (
            ({"sanitization_digest": None}, "PENDING", R.GAP_NOT_SANITIZED),
            ({"rights": []}, "BLOCKED", R.GAP_RIGHTS_UNKNOWN),
        ):
            memo = self.memo(option("private_storage", **change))
            missing = (R.GAP_CONTROLS_MISSING,) if change.get("rights") == [] else ()
            self.assertStopped(memo, "private_storage", outcome, code, *missing)
        self.assertEqual(
            self.codes(self.memo(), "private_storage"), ("PENDING", [R.GAP_NOT_ASSESSED])
        )

    def test_the_cheapest_repair_is_proposed(self) -> None:
        dear = option("retrieval_improvement", option_id="a-dear", one_time_microusd=200_000_000)
        memo = self.memo(dear, option("retrieval_improvement", option_id="b-cheap"))
        self.assertEqual(memo["proposed_option_id"], "b-cheap")

    def test_refused_plans(self) -> None:
        good = plan(self.analysis, [option("retrieval_improvement")])
        for code, change in (
            (R.GAP_PLAN_STALE, {"analysis_digest": name("older analysis")}),
            (R.GAP_EXPIRED, {"expires": NOW}),
            (R.GAP_DOCUMENT_INVALID, {"written_on": "2026-01-20T12:00:01Z"}),
            (R.GAP_DOCUMENT_INVALID, {"options": good["options"] * 2}),
            (R.GAP_DOCUMENT_INVALID, {"options": [good["options"][0] | {"option_id": "stop"}]}),
        ):
            self.assertReason(code, write_memo, self.analysis, good | change, NOW)
        impossible = option("retrieval_improvement", result=result(15, 61))
        self.assertReason(
            R.GAP_DOCUMENT_INVALID,
            write_memo,
            self.analysis,
            plan(self.analysis, [impossible]),
            NOW,
        )
        changed = self.analysis | {"basis": "SIMULATED"}
        self.assertReason(R.GAP_DOCUMENT_INVALID, write_memo, changed, good, NOW)

    def test_only_the_owner_approves_and_only_this_memo(self) -> None:
        memo = self.memo(option("retrieval_improvement"))

        def approved(later: str = NOW, held: Any = memo, **changes: Any) -> str | None:
            decision = {
                "receipt_digest": name("receipt"), "subject_digest": memo["memo_digest"],
                "decision_type": SCOPE, "role": "release_owner", "identity_ref": "owner-one",
                "decided_at": NOW, "expires": "2026-02-01T00:00:00Z",
            }  # fmt: skip
            reviews = Reviews()
            reviews.held.append(HumanDecision(**decision | changes))
            return approved_option(held, reviews, later)

        self.assertEqual(approved(), "retrieval-improvement")
        self.assertIsNone(approved(role="implementer"))
        self.assertIsNone(approved(decision_type="supervised_use"))
        self.assertIsNone(approved(decided_at="2026-01-21T00:00:00Z"))
        self.assertIsNone(approved(decided_at="2026-01-19T00:00:00Z"))
        self.assertIsNone(approved(later="2026-02-01T00:00:00Z"))
        self.assertIsNone(approved(later=memo["expires"], expires=None))
        other = self.memo(option("retrieval_improvement"), budget_microusd=999_999_999)
        self.assertIsNone(approved(held=other))

        careless = Reviews()
        careless.add(SCOPE, name("something else"), "owner-one", "release_owner")
        self.assertIsNone(approved_option(memo, careless, NOW))
        nothing = self.memo()
        self.assertIsNone(approved(held=nothing, subject_digest=nothing["memo_digest"]))

    def test_command_line(self) -> None:
        source = str(ROOT / "observations.json")
        code, output = run_cli("gap", "analyse", source)
        self.assertEqual((code, output), (0, self.analysis))
        code, output = run_cli(
            "gap", "memo", source, "--plan", str(ROOT / "retrieval/plan.json"), "--as-of", NOW
        )
        self.assertEqual(code, 4)
        self.assertEqual(pretty(output), (ROOT / "retrieval/memo.json").read_text())
        code, output = run_cli("gap", "compare", str(ROOT / "retrieval/comparison.json"))
        self.assertEqual((code, output), (0, measure(result()["comparison"])))

    def test_paired_scope_and_coverage_are_checked(self) -> None:
        evidence = result()
        body = {
            key: val for key, val in evidence["comparison"].items() if key != "comparison_digest"
        }
        for edit, code in (
            ({"split": "qualification"}, R.GAP_HELD_OUT),
            ({"neither_verified": 59}, R.GAP_DOCUMENT_INVALID),
            (
                {"option": body["option"] | {"conditions_digest": name("different budget")}},
                R.GAP_COMPARISON_MISMATCH,
            ),
        ):
            changed = seal("comparison", body | edit)
            self.assertReason(code, measure, changed)
        for field in ("evidence_digest", "system_digest", "cohort_digest"):
            arms = {
                side: body[side] | {field: name(f"new {field} {side}")}
                for side in (
                    "baseline",
                    "option",
                )
            }
            if field == "cohort_digest":
                arms["option"][field] = arms["baseline"][field]
            comparison = seal("comparison", body | arms)
            measured = evidence | {
                "comparison": comparison,
                "comparison_digest": comparison["comparison_digest"],
            }
            memo = self.memo(option("retrieval_improvement", result=measured))
            self.assertStopped(memo, "retrieval_improvement", "BLOCKED", R.GAP_COMPARISON_MISMATCH)
        comparison = seal("comparison", body | {"option": body["option"] | {"attempted": 59}})
        incomplete = evidence | {
            "comparison": comparison,
            "comparison_digest": comparison["comparison_digest"],
        }
        memo = self.memo(option("retrieval_improvement", result=incomplete))
        self.assertStopped(memo, "retrieval_improvement", "PENDING", R.GAP_COMPARISON_INCOMPLETE)

    def test_quality_blocks_a_repair_with_a_positive_cost_case(self) -> None:
        evidence = result()
        body = {
            key: val for key, val in evidence["comparison"].items() if key != "comparison_digest"
        }
        for edit, code in (
            ({"supported_citations": 49}, R.GAP_QUALITY_REGRESSION),
            ({"critical_failures": 1}, R.GAP_CRITICAL_FAILURE),
        ):
            comparison = seal("comparison", body | {"option": body["option"] | edit})
            evidence |= {
                "comparison": comparison,
                "comparison_digest": comparison["comparison_digest"],
            }
            memo = self.memo(option("retrieval_improvement", result=evidence))
            self.assertStopped(memo, "retrieval_improvement", "BLOCKED", code)

    def test_controls_expiry_and_verified_data_are_required(self) -> None:
        base = option("model_adaptation")
        controls = {
            key: value for key, value in base["controls"].items() if key != "controls_digest"
        }
        for edit, code in (
            ({"expires": NOW}, R.GAP_CONTROLS_STALE),
            ({"policy_revision": name("stale policy")}, R.GAP_CONTROLS_STALE),
            ({"right_receipts": [name("another decision")]}, R.GAP_CONTROLS_STALE),
            ({"contamination": "UNKNOWN"}, R.GAP_LINEAGE_UNVERIFIED),
        ):
            updated = seal("controls", controls | edit)
            memo = self.memo(*self.adaptation(controls=updated), **self.qualified())
            self.assertStopped(memo, "model_adaptation", "BLOCKED", code)

    def test_scope_receipt_preserves_one_explicit_owner_choice(self) -> None:
        storage = option("private_storage")
        memo = self.memo(storage)
        option_id = storage["option_id"]
        subject = scope_subject(memo, option_id)
        reviews = Reviews()
        self.assertIsNone(recorded_scope(memo, option_id, reviews, NOW))
        reviews.add(SCOPE, subject, "owner-one", "release_owner")
        reviews.held[-1] = dataclasses.replace(reviews.held[-1], decided_at=NOW)
        receipt = recorded_scope(memo, option_id, reviews, NOW)
        self.assertIsNotNone(receipt)
        self.assertEqual(receipt["option_id"], option_id)
        self.assertEqual(receipt["rollback_owner_ref"], storage["rollback_owner_ref"])
        self.assertEqual(receipt["controls_digest"], storage["controls"]["controls_digest"])
        self.assertIs(receipt["grants_execution"], False)
        self.assertIsNone(recorded_scope(memo, "stop", reviews, NOW))
        self.assertIsNone(recorded_scope(memo, option_id, reviews, storage["controls"]["expires"]))
        self.assertIsNone(
            recorded_scope(self.memo(storage, budget_microusd=0), option_id, reviews, NOW)
        )


if __name__ == "__main__":
    unittest.main()
