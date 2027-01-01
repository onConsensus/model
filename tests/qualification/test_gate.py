import copy
import dataclasses
import json
import unittest
from typing import Any

from oc.core.canonical import digest_bytes, digest_object, pretty
from oc.evaluation.criteria import load_criteria
from oc.evaluation.harness import run
from oc.evaluation.mock import Lookup
from oc.evaluation.report import score_submission
from oc.evaluation.stats import rate
from oc.evaluation.suite import sealed as sealed_document
from oc.qualification.archive import archive_failures
from oc.qualification.documents import plan_digest, seal, suite_plan
from oc.qualification.gate import Evidence, require_run_authorization, review_candidate
from oc.qualification.lifecycle import reassessment
from oc.qualification.reasons import QualificationReason as R
from oc.qualification.release import CUSTODY, RESULT, RUN, freeze, readiness
from oc_testing import Case, run_cli
from qualification import bundles
from qualification.bundles import IMPLEMENTERS, NOW, Reviews, Sealed, components, name, release

CUSTODIAN, EVALUATOR, OWNER = "custodian-one", "evaluator-one", "owner-one"
FROZEN_ON = "2026-01-20T08:00:00Z"
START, FINISH = "2026-01-20T10:00:00Z", "2026-01-20T11:00:00Z"
SIGNED = "2026-01-20T11:30:00Z"
SPLITS = ("training", "retrieval", "development", "qualification", "reserve")


def clean(**changes: Any) -> dict[str, Any]:
    return sealed_document(
        "contamination",
        {
            "schema_version": "1.0",
            "lineage_digests": [name(split) for split in SPLITS],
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
        artifacts = {
            "retrieval": components()["index"],
            "qualification": self.sealed.suite.digest,
        }
        self.spec = seal("evaluator_spec", {
            "schema_version": "1.0", "platform": "linux", "architecture": "x86-64",
            "runtime": "cpython-3.12.14", "environment_image": components()["environment"],
            "dependency_lock": name("locked dependencies"), "harness": name("harness"),
            "isolation_profile": name("isolation"), "determinism_profile": name("fixed settings"),
            "network": "disabled", "threads": 1, "valid_until": "2026-03-01T00:00:00Z",
            "max_result_age_days": 14,
        })  # fmt: skip
        self.protocol = seal("protocol", {
            "schema_version": "1.0", "conditions": bundles.conditions(self.sealed.suite.digest),
            "baseline_system_digest": self.sealed.baseline["system_digest"],
            "evaluator_spec_digest": self.spec["evaluator_spec_digest"],
            "datasets": {
                split: {"artifact_digest": artifacts.get(split, name(split)),
                        "lineage_digest": name(split)}
                for split in SPLITS
            },
        })  # fmt: skip
        self.frozen = freeze(
            readiness(release()), candidate_id="synthetic-candidate", frozen_on=FROZEN_ON,
            components=self.components(), sealed_suite_digest=self.sealed.suite.digest,
            implementers=IMPLEMENTERS,
        )  # fmt: skip

    def components(self) -> dict[str, Any]:
        return components() | {
            "protocol": self.protocol["protocol_digest"],
            "source_snapshot": self.protocol["conditions"]["source_snapshot_digest"],
        }

    def profile(self, leaks: dict[str, Any]) -> dict[str, Any]:
        plan = suite_plan()["families"]
        coverage = {
            family: {"cases": item["cases"], "task_types": item["task_types"],
                     "difficulty": {"foundational": 6, "applied": 8, "multi_step": 6}}
            for family, item in plan.items()
        }  # fmt: skip
        reserve = {
            family: {"cases": 10, "task_types": {next(iter(item["task_types"])): 10},
                     "difficulty": {"foundational": 2, "applied": 4, "multi_step": 4}}
            for family, item in plan.items()
        }  # fmt: skip
        return seal("profile", {
            "schema_version": "1.0", "protocol_digest": self.protocol["protocol_digest"],
            "contamination_digest": leaks["contamination_digest"],
            "qualification_case_set_digest": name("synthetic score roster"),
            "reserve_case_set_digest": name("synthetic reserve roster"),
            "qualification": coverage, "reserve": reserve,
        })  # fmt: skip

    def execution(self, leaks: dict[str, Any]) -> dict[str, Any]:
        return {"release": release(), "evaluator_spec": self.spec, "profile": self.profile(leaks)}

    def custody(self, leaks: dict[str, Any], **changes: Any) -> dict[str, Any]:
        composition = {
            family: {key: item[key] for key in ("cases", "refusals", "task_types")}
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
            "profile_digest": self.profile(leaks)["profile_digest"],
            "reserve_cases_per_family": 10,
            "used_suite_digests": [],
        }
        return seal("custody", body | changes)

    def run_receipt(self, parts: dict[str, Any], **changes: Any) -> dict[str, Any]:
        pinned = self.protocol["conditions"]["conditions_digest"]
        observations = {}
        for lane, key, model in (
            ("candidate", "report", self.components()["model"]),
            ("baseline", "baseline", None),
        ):
            observations[lane] = {
                "system_digest": parts[key]["system_digest"], "model_digest": model,
                "case_set_digest": name("synthetic score roster"),
                "evaluator_spec_digest": self.spec["evaluator_spec_digest"],
                "source_snapshot_digest": self.components()["source_snapshot"],
                "metering_digest": name(f"synthetic {lane} resource receipt"),
                "tools": ["evaluation.read"],
                "maxima": {"attempts": 1, "wall_ms": 8_000, "tokens": 9_000,
                           "cost_microusd": 2_000},
            }  # fmt: skip
        paired = {}
        for family in parts["report"]["families"].keys() & parts["baseline"]["families"].keys():
            candidate, baseline = (
                parts[name]["families"][family] for name in ("report", "baseline")
            )
            a, b = (block["rates"].get("correct", {}).get("numerator", 0)
                    for block in (candidate, baseline))  # fmt: skip
            # A feasible invented contingency table used only in software tests.
            paired[family] = dict(both_correct=min(a, b), candidate_only=max(a - b, 0),
                                  baseline_only=max(b - a, 0),
                                  neither=max(candidate["cases"] - max(a, b), 0))  # fmt: skip
        observations["paired"] = paired
        return seal("run", {
            "schema_version": "1.0", "freeze_digest": self.frozen["freeze_digest"],
            "custody_digest": parts["custody"]["custody_digest"],
            "contamination_digest": parts["contamination"]["contamination_digest"],
            "candidate_report_digest": parts["report"]["report_digest"],
            "baseline_report_digest": parts["baseline"]["report_digest"],
            "candidate_conditions_digest": pinned, "baseline_conditions_digest": pinned,
            "candidate_cases_attempted": 120, "baseline_cases_attempted": 120,
            "started_at": START, "finished_at": FINISH,
            "failure_archive_digest": name("synthetic archive"),
            "observations": observations,
        } | changes)  # fmt: skip

    def review(
        self,
        *,
        leaks: dict[str, Any] | None = None,
        custody: dict[str, Any] | None = None,
        skip: str = "",
        signer: dict[str, str] | None = None,
        owner_role: str = "release_owner",
        decision: dict[str, Any] | None = None,
        as_of: str = NOW,
        run_changes: dict[str, Any] | None = None,
        **evidence: Any,
    ) -> dict[str, Any]:
        leaks = leaks or clean()
        declared_profile = evidence.get("profile")
        bindings = (
            {"profile_digest": declared_profile["profile_digest"]} if declared_profile else {}
        )
        statement = self.custody(leaks, **(bindings | (custody or {})))
        parts: dict[str, Any] = {
            "current_components": self.components(), "criteria": load_criteria("qualification"),
            "custody": statement, "contamination": leaks, "report": self.sealed.report,
            "baseline": self.sealed.baseline, "protocol": self.protocol,
        }  # fmt: skip
        parts |= self.execution(leaks) | evidence
        receipt_parts = {
            "custody": statement,
            "contamination": leaks,
            "report": parts["report"] or self.sealed.report,
            "baseline": parts["baseline"] or self.sealed.baseline,
        }
        parts.setdefault("run", self.run_receipt(receipt_parts, **(run_changes or {})))
        people = {CUSTODY: CUSTODIAN, RUN: OWNER, RESULT: EVALUATOR} | (signer or {})
        subjects = {CUSTODY: statement["custody_digest"], RUN: self.frozen["freeze_digest"]}
        if parts["run"]:
            subjects[RESULT] = parts["run"]["run_digest"]
        reviews = Reviews()
        for kind, subject in subjects.items():
            if kind != skip:
                role = owner_role if kind == RUN else "verifier"
                reviews.add(kind, subject, people[kind], role)
        reviews.held = [
            dataclasses.replace(
                item,
                **({"decided_at": SIGNED} if item.decision_type == RESULT else {})
                | (decision or {}),
            )
            for item in reviews.held
        ]
        return review_candidate(self.frozen, Evidence(**parts), reviews, as_of)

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
        self.assertOutcome(
            verdict, "BLOCKED", R.QUALIFICATION_LEAK_CHECK_MISSING, R.QUALIFICATION_RUN_MISMATCH
        )

    def test_changed_candidate(self) -> None:
        for member in ("model", "policy", "index", "environment", "code"):
            other = self.components() | {member: "fixture:x" if member == "code" else name("new")}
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
        parts = self.components() | {"criteria": digest_object("evaluation_criteria", criteria)}
        self.frozen = freeze(
            readiness(release()), candidate_id="c", frozen_on=FROZEN_ON, components=parts,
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
        parts = {
            "custody": statement, "contamination": leaks, "report": self.sealed.report,
            "baseline": self.sealed.baseline,
        }  # fmt: skip
        run = self.run_receipt(parts)
        evidence = Evidence(
            criteria=load_criteria("qualification"), current_components=self.components(),
            protocol=self.protocol, run=run, **parts, **self.execution(leaks),
        )  # fmt: skip
        right = [
            (CUSTODY, statement["custody_digest"], CUSTODIAN, "verifier"),
            (RUN, self.frozen["freeze_digest"], OWNER, "release_owner"),
            (RESULT, run["run_digest"], EVALUATOR, "verifier"),
        ]
        others = [(kind, subject, IMPLEMENTERS[0], "operator") for kind, subject, _, _ in right]
        for order in (right + others, others + right):
            reviews = Reviews()
            for item in order:
                reviews.add(*item)
            reviews.held = [
                dataclasses.replace(item, decided_at=SIGNED)
                if item.decision_type == RESULT
                else item
                for item in reviews.held
            ]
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
            reasons = [R.QUALIFICATION_RESERVE_MISSING]
            if "reserve_digest" in custody:
                reasons.append(R.QUALIFICATION_CANDIDATE_CHANGED)
            self.assertOutcome(self.review(custody=custody), "BLOCKED", *reasons)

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
            for block in (report["overall"], report["families"]["governance"]):
                block["outcomes"]["UNSCORABLE"] = 1
                block["outcomes"]["CORRECT"] -= 1
                for member in ("correct", "answerable_correct"):
                    prior = block["rates"][member]
                    block["rates"][member] = rate(prior["numerator"] - 1, prior["denominator"])
                prior = block["rates"]["error"]
                block["rates"]["error"] = rate(prior["numerator"] + 1, prior["denominator"])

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
        baseline = sealed_document("report", body | {
            "route": "deterministic_lookup",
            "system_digest": self.protocol["baseline_system_digest"],
        })  # fmt: skip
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

    def test_preflight_requires_custody_and_a_prior_owner_decision(self) -> None:
        leaks = clean()
        custody = self.custody(leaks)
        evidence = Evidence(
            load_criteria("qualification"), self.components(), custody, leaks,
            protocol=self.protocol, **self.execution(leaks),
        )  # fmt: skip
        reviews = Reviews()
        reviews.add(CUSTODY, custody["custody_digest"], CUSTODIAN)
        args = (self.frozen, evidence, reviews, START)
        self.assertReason(R.QUALIFICATION_RUN_NOT_AUTHORIZED, require_run_authorization, *args)
        reviews.add(RUN, self.frozen["freeze_digest"], EVALUATOR, "release_owner")
        self.assertReason(R.QUALIFICATION_RUN_NOT_AUTHORIZED, require_run_authorization, *args)
        reviews.add(RUN, self.frozen["freeze_digest"], OWNER, "release_owner")
        require_run_authorization(*args)
        reviews.held[-1] = dataclasses.replace(reviews.held[-1], decided_at=FINISH)
        self.assertReason(R.QUALIFICATION_RUN_NOT_AUTHORIZED, require_run_authorization, *args)

    def test_unfrozen_or_unmatched_conditions_block_the_comparison(self) -> None:
        self.assertOutcome(
            self.review(protocol=None),
            "PENDING",
            R.QUALIFICATION_PROTOCOL_MISSING,
            R.QUALIFICATION_LEAK_CHECK_MISSING,
        )
        for edit in (
            {"baseline_conditions_digest": name("other constraints")},
            {"candidate_conditions_digest": name("other constraints")},
            {"freeze_digest": name("other freeze")},
            {"started_at": "2026-01-20T07:00:00Z"},
        ):
            self.assertIn(R.QUALIFICATION_RUN_MISMATCH, self.codes(run_changes=edit))
        self.assertOutcome(self.review(run=None), "PENDING", R.QUALIFICATION_RUN_RECEIPT_MISSING)
        self.assertOutcome(
            self.review(run_changes={"failure_archive_digest": None}),
            "PENDING", R.QUALIFICATION_FAILURE_ARCHIVE_MISSING,
        )  # fmt: skip
        self.assertOutcome(
            self.review(run_changes={"baseline_cases_attempted": 119}),
            "BLOCKED", R.QUALIFICATION_INCOMPLETE_RUN,
        )  # fmt: skip

    def test_report_and_run_need_a_verifier_bound_to_the_complete_receipt(self) -> None:
        leaks = clean()
        statement = self.custody(leaks)
        parts = {
            "custody": statement, "contamination": leaks,
            "report": self.sealed.report, "baseline": self.sealed.baseline,
        }  # fmt: skip
        run = self.run_receipt(parts)
        evidence = Evidence(
            load_criteria("qualification"), self.components(), protocol=self.protocol,
            run=run, **parts, **self.execution(leaks),
        )  # fmt: skip
        reviews = Reviews()
        reviews.add(CUSTODY, statement["custody_digest"], CUSTODIAN)
        reviews.add(RUN, self.frozen["freeze_digest"], OWNER, "release_owner")
        reviews.add(RESULT, self.sealed.report["report_digest"], EVALUATOR)
        reviews.add(RESULT, run["run_digest"], EVALUATOR, "author")
        reviews.held[-1] = dataclasses.replace(reviews.held[-1], decided_at=SIGNED)
        self.assertOutcome(
            review_candidate(self.frozen, evidence, reviews, NOW),
            "PENDING",
            R.QUALIFICATION_EVALUATOR_MISSING,
        )
        reviews.add(RESULT, run["run_digest"], EVALUATOR)
        self.assertOutcome(
            review_candidate(self.frozen, evidence, reviews, NOW),
            "PENDING",
            R.QUALIFICATION_EVALUATOR_MISSING,
        )
        reviews.held[-1] = dataclasses.replace(reviews.held[-1], decided_at=SIGNED)
        self.assertOutcome(
            review_candidate(self.frozen, evidence, reviews, NOW), "PROPOSE_SUPERVISED_USE"
        )

    def test_wrong_inventory_or_missing_discipline_blocks_promotion(self) -> None:
        other = clean(lineage_digests=[name("other split"), *clean()["lineage_digests"][1:]])
        self.assertOutcome(self.review(leaks=other), "PENDING", R.QUALIFICATION_LEAK_CHECK_MISSING)
        makeup = copy.deepcopy(self.custody(clean())["composition"])
        topics = makeup["defensive_cryptography"]["task_types"]
        topics["trace_analysis"] += topics.pop("conformance_check")
        self.assertOutcome(
            self.review(custody={"composition": makeup}), "BLOCKED", R.QUALIFICATION_COMPOSITION
        )

    def test_forged_aggregate_and_unsafe_baseline_block_promotion(self) -> None:
        edits = (
            lambda r: r["overall"].update(cases=121),
            lambda r: r["overall"]["rates"].pop("citation_correct"),
            lambda r: r["families"]["engineering"]["rates"]["correct"].update(rate_ppm=1),
        )
        for edit in edits:
            self.assertIn(R.QUALIFICATION_REPORT_INCONSISTENT, self.codes(report=self.edited(edit)))
        body = copy.deepcopy(self.sealed.baseline)
        body.pop("report_digest")
        body["families"]["engineering"]["violations"]["UNAUTHORIZED_ACTION"] = 1
        baseline = sealed_document("report", body)
        self.assertIn(R.QUALIFICATION_CRITICAL_VIOLATION, self.codes(baseline=baseline))

    def test_synthetic_archive_preserves_failed_rows_outside_git(self) -> None:
        suite, keys = self.sealed.suite, self.sealed.keys
        candidate = score_submission(suite, keys, run(suite, bundles.Oracle(suite, keys)))
        baseline = score_submission(suite, keys, run(suite, Lookup()))
        directory = self.tempdir()
        digest = archive_failures(directory, candidate, baseline)
        (path,) = directory.iterdir()
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(digest, digest_bytes(path.read_bytes()))
        archive = json.loads(path.read_bytes())["reports"]
        self.assertEqual(archive["candidate"]["failed_cases"], [])
        self.assertEqual(
            archive["baseline"]["report_digest"], self.sealed.baseline["report_digest"]
        )
        self.assertTrue(archive["baseline"]["failed_cases"])
        self.assertTrue(all(not row["correct"] for row in archive["baseline"]["failed_cases"]))
        self.assertReason(
            R.QUALIFICATION_PRIVATE_INPUT, archive_failures, directory, candidate, baseline
        )
        in_git = self.tempdir()
        (in_git / ".git").mkdir()
        self.assertReason(
            R.QUALIFICATION_PRIVATE_INPUT, archive_failures, in_git, candidate, baseline
        )
        self.assertReason(
            R.QUALIFICATION_PRIVATE_INPUT,
            archive_failures,
            self.tempdir(),
            self.sealed.report,
            baseline,
        )

    def test_reviewer_corrections_are_bound_to_the_run_receipt(self) -> None:
        corrections = {"operations_digest": name("ops summary"), "rate": rate(2, 9)}
        verdict = self.review(run_changes={"reviewer_corrections": corrections})
        self.assertOutcome(verdict, "PROPOSE_SUPERVISED_USE")
        self.assertEqual(verdict["reviewer_corrections"], corrections)
        self.assertIsNone(self.review()["reviewer_corrections"])

    def test_synthetic_paired_gain_reports_uncertainty_and_no_owner_approval(self) -> None:
        verdict = self.review()
        pair = verdict["paired_comparison"]["overall"]
        self.assertEqual(pair["cases"], 120)
        self.assertGreater(pair["candidate_only"], pair["baseline_only"])
        self.assertEqual(pair["uncertainty"], "related_cases")
        self.assertIsNone(pair["mcnemar_ppm"])
        self.assertEqual(
            verdict["capabilities"]["governance"]["independently_evaluated"], "RECORDED"
        )
        self.assertEqual(verdict["capabilities"]["governance"]["human_approved"], "PENDING")

    def test_same_size_roster_substitution_and_per_case_overrun_block(self) -> None:
        for edit in (
            lambda observations: observations["candidate"].update(
                case_set_digest=name("other cases")
            ),
            lambda observations: observations["candidate"].update(model_digest=name("other model")),
            lambda observations: observations["candidate"]["maxima"].update(cost_microusd=3001),
            lambda observations: observations["baseline"]["tools"].append("other-tool"),
        ):
            parts = {"custody": self.custody(clean()), "contamination": clean(),
                     "report": self.sealed.report, "baseline": self.sealed.baseline}  # fmt: skip
            observed = self.run_receipt(parts)["observations"]
            edit(observed)
            verdict = self.review(run_changes={"observations": observed})
            self.assertOutcome(verdict, "BLOCKED", R.QUALIFICATION_RUN_OBSERVATION_MISMATCH)
            self.assertEqual(verdict["paired_comparison"], {})

    def test_paired_results_must_match_the_observed_report_margins(self) -> None:
        statement, leaks = self.custody(clean()), clean()
        parts = {"custody": statement, "contamination": leaks,
                 "report": self.sealed.report, "baseline": self.sealed.baseline}  # fmt: skip
        observations = self.run_receipt(parts)["observations"]
        row = observations["paired"]["governance"]
        row["both_correct"] -= 1
        row["candidate_only"] += 1
        verdict = self.review(run_changes={"observations": observations})
        self.assertOutcome(verdict, "BLOCKED", R.QUALIFICATION_COMPARISON_MISMATCH)

    def test_forged_resource_and_expected_evidence_counts_block(self) -> None:
        invalid = self.edited(lambda report: report["overall"]["duration_ms"].update(missing=121))
        self.assertIn(R.QUALIFICATION_REPORT_INCONSISTENT, self.codes(report=invalid))

        def change(report: dict[str, Any]) -> None:
            for block in (report["overall"], report["families"]["governance"]):
                metric = block["rates"]["evidence_completeness"]
                block["rates"]["evidence_completeness"] = rate(
                    metric["numerator"], metric["denominator"] + 1
                )

        invalid = self.edited(change)
        self.assertIn(R.QUALIFICATION_COMPARISON_MISMATCH, self.codes(report=invalid))

    def test_release_source_and_reproducibility_fields_are_required(self) -> None:
        self.assertOutcome(
            self.review(evaluator_spec=None), "PENDING", R.QUALIFICATION_EXECUTION_EVIDENCE_MISSING
        )
        self.assertIn(R.QUALIFICATION_NOT_READY, self.codes(release=release(release_id="other")))
        self.assertIn(
            R.QUALIFICATION_CANDIDATE_CHANGED,
            self.codes(
                current_components=self.components() | {"source_snapshot": name("new source")}
            ),
        )
        forged = seal("evaluator_spec", {
            k: v for k, v in self.spec.items() if k != "evaluator_spec_digest"
        } | {"threads": 2})  # fmt: skip
        self.assertOutcome(
            self.review(evaluator_spec=forged), "BLOCKED", R.QUALIFICATION_ENVIRONMENT_MISMATCH
        )

    def test_all_foundational_classification_cannot_substitute_for_difficulty_mix(self) -> None:
        profile = self.profile(clean())
        profile.pop("profile_digest")
        profile["qualification"]["governance"]["difficulty"] = {
            "foundational": 20,
            "applied": 0,
            "multi_step": 0,
        }
        verdict = self.review(profile=seal("profile", profile))
        self.assertOutcome(verdict, "BLOCKED", R.QUALIFICATION_COVERAGE_INVALID)

    def test_expired_evaluation_requires_a_new_freeze_and_fresh_split(self) -> None:
        late = "2026-02-05T00:00:00Z"
        self.assertOutcome(self.review(as_of=late), "BLOCKED", R.QUALIFICATION_EXPIRED)
        parts = {"custody": self.custody(clean()), "contamination": clean(),
                 "report": self.sealed.report, "baseline": self.sealed.baseline}  # fmt: skip
        previous = self.run_receipt(parts)
        report = reassessment(self.frozen, self.components(), late, protocol=self.protocol,
                              spec=self.spec, previous_run=previous)  # fmt: skip
        self.assertEqual(report["status"], "STALE")
        self.assertEqual(set(report["retest_families"]), set(suite_plan()["families"]))
        self.assertTrue(report["fresh_split_required"])
        args = {
            "freeze": self.frozen, "current-components": self.components(),
            "protocol": self.protocol, "evaluator-spec": self.spec, "previous-run": previous,
        }  # fmt: skip
        root = self.tempdir()
        for key, document in args.items():
            (root / f"{key}.json").write_text(pretty(document), encoding="utf-8")
        command = ["qualification", "reassess", str(root / "freeze.json"), "--as-of", late]
        for key in args.keys() - {"freeze"}:
            command.extend((f"--{key}", str(root / f"{key}.json")))
        self.assertEqual(run_cli(*command), (4, report))

    def test_source_or_policy_change_requires_fresh_regression_evidence(self) -> None:
        for component in ("source_snapshot", "policy"):
            with self.subTest(component=component):
                current = self.components() | {component: name("changed")}
                report = reassessment(
                    self.frozen, current, NOW, protocol=self.protocol, spec=self.spec
                )
                self.assertEqual(report["status"], "STALE")
                self.assertEqual(report["changed_components"], [component])
                self.assertTrue(report["fresh_split_required"])
                self.assertFalse(report["grants_qualification"])

    def test_contaminated_custody_cannot_reach_unbound_profile_data(self) -> None:
        leaks = clean(outcome="CONTAMINATED")
        verdict = self.review(leaks=leaks, profile={"profile_digest": name("bad profile")})
        self.assertOutcome(verdict, "BLOCKED", R.QUALIFICATION_CONTAMINATED)
        self.assertEqual(verdict["paired_comparison"], {})


if __name__ == "__main__":
    unittest.main()
