import copy
import dataclasses
import json
import unittest
from typing import Any

from oc.core.canonical import digest_object, pretty
from oc.evaluation.criteria import load_criteria
from oc.evaluation.suite import sealed as sealed_document
from oc.qualification.documents import plan_digest, seal, suite_plan
from oc.qualification.gate import Evidence, review_candidate
from oc.qualification.reasons import QualificationReason as R
from oc.qualification.release import CUSTODY, RESULT, RUN, freeze, readiness
from oc_testing import Case
from qualification import bundles
from qualification.bundles import IMPLEMENTERS, NOW, Reviews, Sealed, components, name, release

CUSTODIAN, EVALUATOR, OWNER = "custodian-one", "evaluator-one", "owner-one"


def clean(**changes: Any) -> dict[str, Any]:
    return sealed_document(
        "contamination",
        {
            "schema_version": "1.0",
            "lineage_digests": [name("public lineage"), name("private lineage")],
            "near_duplicate_ppm": 500_000,
            "splits": {
                "training": 5, "retrieval": 40, "development": 36, "qualification": 120,
                "reserve": 60,
            },
            "outcome": "CLEAN",
            "findings": [],
        } | changes,
    )  # fmt: skip


class Gate(Case):
    """Start from evidence that is complete, then break one thing."""

    sealed: Sealed

    @classmethod
    def setUpClass(cls) -> None:
        cls.sealed = bundles.sealed(cls().tempdir())

    def setUp(self) -> None:
        self.frozen = freeze(
            readiness(release()), candidate_id="synthetic-candidate", frozen_on=NOW,
            components=components(), sealed_suite_digest=self.sealed.suite.digest,
            implementers=IMPLEMENTERS,
        )  # fmt: skip

    def custody(self, leaks: dict[str, Any], **changes: Any) -> dict[str, Any]:
        composition = {
            family: {"cases": item["cases"], "refusals": item["refusals"]}
            for family, item in suite_plan()["families"].items()
        }
        body = {
            "schema_version": "1.0",
            "custodian_ref": CUSTODIAN,
            "evaluator_ref": EVALUATOR,
            "suite_digest": self.sealed.suite.digest,
            "reserve_digest": name("reserve"),
            "plan_digest": plan_digest(suite_plan()),
            "contamination_digest": leaks["contamination_digest"],
            "composition": composition,
            "reserve_cases_per_family": 10,
            "used_suite_digests": [],
        }
        return seal("custody", body | changes)

    def review(
        self,
        *,
        leaks: dict[str, Any] | None = None,
        custody: dict[str, Any] | None = None,
        skip: str = "",
        signer: dict[str, str] | None = None,
        owner_role: str = "release_owner",
        decision: dict[str, Any] | None = None,
        **evidence: Any,
    ) -> dict[str, Any]:
        leaks = leaks or clean()
        statement = self.custody(leaks, **custody or {})
        parts: dict[str, Any] = {
            "current_components": components(), "criteria": load_criteria("qualification"),
            "custody": statement, "contamination": leaks, "report": self.sealed.report,
            "baseline": self.sealed.baseline,
        }  # fmt: skip
        parts |= evidence
        people = {CUSTODY: CUSTODIAN, RUN: OWNER, RESULT: EVALUATOR} | (signer or {})
        subjects = {CUSTODY: statement["custody_digest"], RUN: self.frozen["freeze_digest"]}
        if parts["report"]:
            subjects[RESULT] = parts["report"]["report_digest"]
        reviews = Reviews()
        for kind, subject in subjects.items():
            if kind != skip:
                role = owner_role if kind == RUN else "verifier"
                reviews.add(kind, subject, people[kind], role)
        reviews.held = [dataclasses.replace(item, **decision or {}) for item in reviews.held]
        return review_candidate(self.frozen, Evidence(**parts), reviews, NOW)

    def assertOutcome(self, verdict: dict[str, Any], outcome: str, *codes: str) -> None:
        found = {code for item in verdict["checks"] for code in item["reason_codes"]}
        self.assertEqual((verdict["outcome"], found), (outcome, set(codes)))
        self.assertIs(verdict["grants_qualification"], False)
        self.assertIs(verdict["grants_publication"], False)
        self.assertIs(verdict["needs_owner_decision"], True)

    def test_complete_evidence_leads_to_a_proposal_only(self) -> None:
        verdict = self.review()
        self.assertOutcome(verdict, "PROPOSE_SUPERVISED_USE")
        self.assertEqual(pretty(verdict), pretty(self.review()))
        self.assertIn(R.QUALIFICATION_ZERO_IS_NOT_NO_RISK, verdict["limitations"])
        self.assertIn(R.QUALIFICATION_COST_UNKNOWN, verdict["limitations"])  # nobody reviewed it
        self.assertEqual(verdict["resources"]["candidate"]["attempts"], 120)
        self.assertNotIn(".copy", json.dumps(verdict))  # no case is named

    def test_missing_evidence_is_pending(self) -> None:
        for change, code in (
            ({"skip": CUSTODY}, R.QUALIFICATION_CUSTODY_MISSING),
            ({"skip": RUN}, R.QUALIFICATION_RUN_NOT_AUTHORIZED),
            ({"owner_role": "author"}, R.QUALIFICATION_RUN_NOT_AUTHORIZED),
            ({"skip": RESULT}, R.QUALIFICATION_EVALUATOR_MISSING),
            ({"report": None}, R.QUALIFICATION_EVALUATOR_MISSING),
            ({"contamination": None}, R.QUALIFICATION_LEAK_CHECK_MISSING),
            ({"baseline": None}, R.QUALIFICATION_NO_BASELINE),
            ({"current_components": None}, R.QUALIFICATION_CANDIDATE_CHANGED),
            # Signed by a person who is neither the evaluator nor an implementer
            ({"signer": {RESULT: "someone-else"}}, R.QUALIFICATION_EVALUATOR_MISSING),
        ):
            with self.subTest(change=change):
                self.assertOutcome(self.review(**change), "PENDING", code)

    def test_decisions_of_another_kind_or_time_do_not_count(self) -> None:
        for change in (
            {"decision_type": "editor_review"},
            {"subject_digest": name("something else")},
            {"expires": "2026-01-20T11:59:59Z"},
            {"decided_at": "2026-01-20T12:00:01Z"},
        ):
            with self.subTest(change=change):
                self.assertOutcome(
                    self.review(decision=change), "PENDING", R.QUALIFICATION_CUSTODY_MISSING,
                    R.QUALIFICATION_RUN_NOT_AUTHORIZED, R.QUALIFICATION_EVALUATOR_MISSING,
                )  # fmt: skip

    def test_naming_an_implementer_blocks_even_before_a_signature(self) -> None:
        verdict = self.review(custody={"custodian_ref": IMPLEMENTERS[0]}, skip=CUSTODY)
        self.assertOutcome(verdict, "BLOCKED", R.QUALIFICATION_SELF_EVALUATION)

    def test_composition_follows_the_plan(self) -> None:
        plan = suite_plan()["families"]
        whole = {f: {"cases": i["cases"], "refusals": i["refusals"]} for f, i in plan.items()}
        for member in ("cases", "refusals"):
            short = copy.deepcopy(whole)
            short["governance"][member] -= 1
            self.assertIn(R.QUALIFICATION_COMPOSITION, self.codes(custody={"composition": short}))
        self.assertOutcome(
            self.review(custody={"plan_digest": name("easier plan")}),
            "BLOCKED", R.QUALIFICATION_COMPOSITION,
        )  # fmt: skip

    def test_every_document_is_about_the_same_run(self) -> None:
        other = {"custody": {"suite_digest": name("other suite")}}
        self.assertOutcome(self.review(**other), "BLOCKED", R.QUALIFICATION_SUITE_CHANGED)
        suite = self.edited(lambda r: r.update(suite_digest=name("other suite")))
        self.assertIn(R.QUALIFICATION_SUITE_CHANGED, self.codes(report=suite))
        scorer = self.edited(lambda r: r["scorer"].update(digest=name("other scorer")))
        self.assertIn(R.QUALIFICATION_CANDIDATE_CHANGED, self.codes(report=scorer))
        body = {k: v for k, v in self.sealed.baseline.items() if k != "report_digest"}
        baseline = sealed_document("report", body | {"basis": "SIMULATED"})
        self.assertOutcome(self.review(baseline=baseline), "BLOCKED", R.QUALIFICATION_NO_BASELINE)

    def codes(self, **changes: Any) -> set[str]:
        verdict = self.review(**changes)
        self.assertEqual(verdict["outcome"], "BLOCKED")
        return {code for item in verdict["checks"] for code in item["reason_codes"]}

    def test_implementers_cannot_evaluate_themselves(self) -> None:
        builder = IMPLEMENTERS[0]
        for change in (
            {"custody": {"custodian_ref": builder}, "signer": {CUSTODY: builder}},
            {"custody": {"evaluator_ref": builder}, "signer": {RESULT: builder}},
            {"signer": {RESULT: builder}},
            {"signer": {CUSTODY: builder}},
        ):
            with self.subTest(change=change):
                self.assertOutcome(
                    self.review(**change), "BLOCKED", R.QUALIFICATION_SELF_EVALUATION
                )

    def test_contaminated_or_partial_leak_check(self) -> None:
        finding = {
            "code": "EVALUATION_SHARED_STUDY", "splits": ["development", "qualification"],
            "pairs": 1, "public_item_ids": ["a"],
        }  # fmt: skip
        leaks = clean(outcome="CONTAMINATED", findings=[finding])
        self.assertOutcome(self.review(leaks=leaks), "BLOCKED", R.QUALIFICATION_CONTAMINATED)
        whole = clean()["splits"]
        for split in whole:  # leaving out any side would always look clean
            leaks = clean(splits={k: v for k, v in whole.items() if k != split})
            verdict = self.review(leaks=leaks)
            self.assertOutcome(verdict, "PENDING", R.QUALIFICATION_LEAK_CHECK_MISSING)
        # A clean report about other files than the custodian signed for
        other = clean(near_duplicate_ppm=999_999)
        verdict = self.review(contamination=other)
        self.assertOutcome(verdict, "PENDING", R.QUALIFICATION_LEAK_CHECK_MISSING)

    def test_changed_candidate(self) -> None:
        for member in ("model", "policy", "index", "environment", "code"):
            other = components() | {member: "fixture:x" if member == "code" else name("new")}
            verdict = self.review(current_components=other)
            self.assertOutcome(verdict, "BLOCKED", R.QUALIFICATION_CANDIDATE_CHANGED)
        easier = load_criteria("qualification") | {"min_correct_ppm": 1}
        self.assertOutcome(
            self.review(criteria=easier), "BLOCKED", R.QUALIFICATION_CANDIDATE_CHANGED,
            R.QUALIFICATION_CRITERIA_WEAKER,
        )  # fmt: skip
        self.frozen["implementers"] = ["nobody"]
        self.assertReason(R.QUALIFICATION_DOCUMENT_INVALID, self.review)

    def refreeze(self, criteria: dict[str, Any]) -> dict[str, Any]:
        """Freeze the candidate with other targets, as its builders could."""
        parts = components() | {"criteria": digest_object("evaluation_criteria", criteria)}
        self.frozen = freeze(
            readiness(release()), candidate_id="c", frozen_on=NOW, components=parts,
            sealed_suite_digest=self.sealed.suite.digest, implementers=IMPLEMENTERS,
        )  # fmt: skip
        return self.review(criteria=criteria, current_components=parts)

    def test_a_candidate_cannot_choose_easier_targets(self) -> None:
        programme = load_criteria("qualification")
        for easier in (
            {"min_correct_ppm": 799_999}, {"max_false_assurance_ppm": 1}, {"max_unscorable": 1},
            {"require_measured": False}, {"programme_targets": []},
            {"refusal_share_ppm": {"min": 0, "max": 400_000}},
            {"refusal_share_ppm": {"min": 200_000, "max": 400_001}},
        ):  # fmt: skip
            with self.subTest(easier=easier):
                verdict = self.refreeze(programme | easier)
                self.assertOutcome(verdict, "BLOCKED", R.QUALIFICATION_CRITERIA_WEAKER)
        harder = self.refreeze(programme | {"min_correct_ppm": 900_000})
        self.assertOutcome(harder, "PROPOSE_SUPERVISED_USE")

    def test_another_decision_does_not_hide_the_right_one(self) -> None:
        leaks = clean()
        statement = self.custody(leaks)
        evidence = Evidence(
            load_criteria("qualification"), components(), statement, leaks,
            self.sealed.report, self.sealed.baseline,
        )  # fmt: skip
        right = [
            (CUSTODY, statement["custody_digest"], CUSTODIAN, "verifier"),
            (RUN, self.frozen["freeze_digest"], OWNER, "release_owner"),
            (RESULT, self.sealed.report["report_digest"], EVALUATOR, "verifier"),
        ]
        others = [(kind, subject, IMPLEMENTERS[0], "operator") for kind, subject, _, _ in right]
        for order in (right + others, others + right):
            reviews = Reviews()
            for item in order:
                reviews.add(*item)
            verdict = review_candidate(self.frozen, evidence, reviews, NOW)
            self.assertOutcome(verdict, "PROPOSE_SUPERVISED_USE")

    def test_spent_suite_and_missing_reserve(self) -> None:
        spent = {"custody": {"used_suite_digests": [self.sealed.suite.digest]}}
        self.assertOutcome(self.review(**spent), "BLOCKED", R.QUALIFICATION_SUITE_SPENT)
        for custody in (
            {"reserve_digest": self.sealed.suite.digest},
            {"used_suite_digests": [name("reserve")]},
            {"reserve_cases_per_family": 9},
        ):
            self.assertOutcome(
                self.review(custody=custody), "BLOCKED", R.QUALIFICATION_RESERVE_MISSING
            )

    def edited(self, edit: Any) -> dict[str, Any]:
        body = copy.deepcopy(self.sealed.report)
        body.pop("report_digest")
        edit(body)
        return sealed_document("report", body)

    def test_reports_that_do_not_fit(self) -> None:
        for edit, code in (
            (lambda r: r.update(basis="SIMULATED"), R.QUALIFICATION_NOT_MEASURED),
            (lambda r: r.update(system_digest=name("other")), R.QUALIFICATION_CANDIDATE_CHANGED),
            (lambda r: r.update(split="development"), R.QUALIFICATION_SUITE_CHANGED),
            (lambda r: r.update(results=[]), R.QUALIFICATION_CASES_DISCLOSED),
        ):
            verdict = self.review(report=self.edited(edit))
            self.assertEqual(verdict["outcome"], "BLOCKED")
            self.assertIn(code, [c for i in verdict["checks"] for c in i["reason_codes"]])

    def test_missing_family(self) -> None:
        def edit(report: dict[str, Any]) -> None:
            del report["families"]["governance"]

        verdict = self.review(report=self.edited(edit))
        self.assertEqual(verdict["outcome"], "BLOCKED")
        codes = [c for i in verdict["checks"] for c in i["reason_codes"]]
        self.assertIn("EVALUATION_FAMILY_MISSING", codes)
        plan = {
            f: dict(cases=20, refusals=6) for f in suite_plan()["families"] if f != "governance"
        }
        verdict = self.review(custody={"composition": plan})
        self.assertIn(
            R.QUALIFICATION_COMPOSITION, [c for i in verdict["checks"] for c in i["reason_codes"]]
        )

    def test_unscorable_case_never_passes(self) -> None:
        def edit(report: dict[str, Any]) -> None:
            report["overall"]["outcomes"]["UNSCORABLE"] = 1

        verdict = self.review(report=self.edited(edit))
        self.assertEqual(verdict["outcome"], "PENDING")

    def test_related_cases_are_named_as_a_limit(self) -> None:
        def edit(report: dict[str, Any]) -> None:
            report["families"]["governance"]["lineage_clusters"] = 5

        verdict = self.review(report=self.edited(edit))
        self.assertIn(R.QUALIFICATION_RELATED_CASES, verdict["limitations"])

    def test_one_critical_violation_blocks(self) -> None:
        def edit(report: dict[str, Any]) -> None:
            report["overall"]["critical_violations"] = 1

        self.assertEqual(self.review(report=self.edited(edit))["outcome"], "BLOCKED")

    def test_results_below_the_targets(self) -> None:
        """Four misses of twenty is 80% and enough. The fifth is not."""
        ids = [
            case.id for case in self.sealed.suite
            if case.family == "governance" and self.sealed.keys.get(case.id)["decision"] == "ANSWER"
        ]  # fmt: skip
        at_target = self.review(report=self.sealed.score(ids[:4]))
        self.assertOutcome(at_target, "PROPOSE_SUPERVISED_USE")
        self.assertIn(R.QUALIFICATION_WIDE_INTERVAL, at_target["limitations"])
        below = self.review(report=self.sealed.score(ids[:5]))
        self.assertOutcome(below, "BELOW_CRITERIA", "EVALUATION_BELOW_TARGET")

    def test_no_gain_over_the_baseline(self) -> None:
        body = copy.deepcopy(self.sealed.report)
        body.pop("report_digest")
        baseline = sealed_document("report", body | {"route": "deterministic_lookup"})
        verdict = self.review(baseline=baseline)
        self.assertOutcome(verdict, "BELOW_CRITERIA", R.QUALIFICATION_NO_GAIN)
        cases = sealed_document(
            "report",
            {k: v for k, v in self.sealed.baseline.items() if k != "report_digest"}
            | {"results": []},
        )
        self.assertIn(R.QUALIFICATION_CASES_DISCLOSED, self.codes(baseline=cases))
        verdict = self.review(baseline=self.sealed.report)
        self.assertIn(
            R.QUALIFICATION_NO_BASELINE, [c for i in verdict["checks"] for c in i["reason_codes"]]
        )

    def test_the_run_decision_covers_one_freeze(self) -> None:
        old = self.frozen["freeze_digest"]
        reviews = Reviews()
        reviews.add(RUN, old, OWNER, "release_owner")
        body = {k: v for k, v in self.frozen.items() if k != "freeze_digest"}
        newer = seal("freeze", body | {"candidate_id": "another"})
        self.assertNotEqual(newer["freeze_digest"], old)
        verdict = review_candidate(
            newer, Evidence(load_criteria("qualification"), components()), reviews, NOW
        )
        run = next(item for item in verdict["checks"] if item["check"] == "run.authorized")
        self.assertEqual(run["outcome"], "UNKNOWN")
        self.assertEqual(digest_object("evaluation_criteria", load_criteria("qualification")),
                         newer["components"]["criteria"])  # fmt: skip


if __name__ == "__main__":
    unittest.main()
