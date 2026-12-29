import unittest
from dataclasses import replace
from typing import Any

from core.test_schema import valid_task
from oc.core.contracts import (
    Assertion,
    Basis,
    Decision,
    HumanAction,
    Locator,
    Outcome,
    Receipt,
    SourceRef,
    Status,
    Support,
    Task,
)
from oc.core.errors import Reason
from oc.core.extensions import known_tools
from oc_testing import Case


def parse(data: Any) -> Task:
    return Task.from_dict(data, known_tools=known_tools())


class Tasks(Case):
    def test_round_trip(self) -> None:
        task = parse(valid_task())
        self.assertEqual(task.to_dict(), valid_task())
        self.assertEqual(parse(task.to_dict()).digest, task.digest)

    def test_refusals_have_specific_codes(self) -> None:
        def change(**members: Any) -> dict[str, Any]:
            return valid_task() | members

        def change_source(**members: Any) -> dict[str, Any]:
            task = valid_task()
            task["source_refs"][1] |= members
            return task

        no_digest = valid_task()
        del no_digest["source_refs"][1]["digest"]
        twice = valid_task()
        twice["source_refs"].append(twice["source_refs"][0])
        no_version = valid_task()
        del no_version["schema_version"]
        cases = [
            (change(schema_version="2.0"), Reason.UNSUPPORTED_VERSION),
            (change(schema_version="1.1"), Reason.UNSUPPORTED_VERSION),
            (change(schema_version=1), Reason.UNSUPPORTED_VERSION),
            (no_version, Reason.UNSUPPORTED_VERSION),
            ([], Reason.UNSUPPORTED_VERSION),
            (change(project="another"), Reason.PROJECT_MISMATCH),
            (change_source(project="another"), Reason.PROJECT_MISMATCH),
            (no_digest, Reason.MISSING_DIGEST),
            (change_source(digest=""), Reason.MISSING_DIGEST),
            (change_source(digest="sha256:abc"), Reason.SCHEMA_INVALID),
            (change(requested_tools=["publish"]), Reason.UNKNOWN_TOOL),
            (change(as_of="2026-02-30T00:00:00Z"), Reason.INVALID_TIMESTAMP),
            (change(actor_role="model"), Reason.SCHEMA_INVALID),
            (change(approved=True), Reason.SCHEMA_INVALID),
            (twice, Reason.DUPLICATE_ID),
        ]
        for data, code in cases:
            with self.subTest(code=code):
                self.assertReason(code, parse, data)


class Receipts(Case):
    def setUp(self) -> None:
        self.task = parse(valid_task())
        self.notes = self.task.source("notes")
        self.passed = Decision(
            check="synthetic",
            subject_digest=self.task.digest,
            policy_revision=self.task.policy_revision,
            as_of=self.task.as_of,
            outcome=Outcome.PASS,
            reason_codes=(),
            decided_by="tests",
        )

    def receipt(self, **members: Any) -> Receipt:
        defaults: dict[str, Any] = {
            "status": Status.ANSWERED,
            "producer_id": "tests",
            "producer_version": "1",
            "next_human_action": HumanAction("editor", "REVIEW_ASSERTIONS"),
            "decisions": (self.passed,),
            "evidence_refs": (self.notes,),
        }
        return Receipt.for_task(self.task, **(defaults | members))

    def assertion(self, basis: Basis, source: str = "notes") -> Assertion:
        return Assertion("text", basis, (Support(source, Locator(1, 1, self.notes.digest)),))

    def test_round_trip_and_tamper(self) -> None:
        data = self.receipt(assertions=(self.assertion(Basis.STATED),)).to_dict()
        self.assertEqual(Receipt.from_dict(data).to_dict(), data)
        data["producer"]["id"] = "someone-else"
        self.assertReason(Reason.DIGEST_MISMATCH, Receipt.from_dict, data)

    def test_unknown_never_passes_a_required_check(self) -> None:
        for outcome in (Outcome.FAIL, Outcome.UNKNOWN):
            bad = replace(self.passed, outcome=outcome, reason_codes=("CHECK_NOT_RUN",))
            self.assertReason(Reason.CHECK_NOT_RUN, self.receipt, decisions=(self.passed, bad))
            optional = replace(bad, required=False)
            self.receipt(decisions=(self.passed, optional))
        self.assertReason(Reason.CHECK_NOT_RUN, self.receipt, decisions=())
        only_optional = replace(self.passed, required=False)
        self.assertReason(Reason.CHECK_NOT_RUN, self.receipt, decisions=(only_optional,))

    def test_assertions_need_an_answer_and_verified_support(self) -> None:
        stated = self.assertion(Basis.STATED)
        self.assertReason(
            Reason.CHECK_NOT_RUN, self.receipt, status=Status.NO_DECISION, assertions=(stated,)
        )
        self.assertReason(
            Reason.EVIDENCE_MISSING, self.receipt, assertions=(stated,), evidence_refs=()
        )
        self.assertReason(
            Reason.EVIDENCE_MISSING, self.receipt, assertions=(replace(stated, support=()),)
        )

    def test_a_basis_needs_a_source_that_can_carry_it(self) -> None:
        stronger = (Basis.MEASURED, Basis.REPRODUCED, Basis.HUMAN_APPROVED, Basis.READER_VISIBLE)
        for basis in stronger:
            with self.subTest(basis=basis):
                self.assertReason(
                    Reason.AUTHORITY_UNPROVEN, self.receipt, assertions=(self.assertion(basis),)
                )

    def test_duplicate_evidence_id_cannot_change_source_authority(self) -> None:
        for references in (
            (self.notes, self.notes),
            (self.notes, replace(self.notes, kind="review_record")),
        ):
            with self.subTest(references=references):
                self.assertReason(
                    Reason.DUPLICATE_ID,
                    self.receipt,
                    assertions=(self.assertion(Basis.HUMAN_APPROVED),),
                    evidence_refs=references,
                )

    def test_decision_made_under_another_policy_or_time(self) -> None:
        for bad in (
            replace(self.passed, policy_revision=self.task.digest),
            replace(self.passed, as_of="2025-01-01T00:00:00Z"),
        ):
            self.assertReason(Reason.POLICY_REVISION_MISMATCH, self.receipt, decisions=(bad,))

    def test_reason_codes_match_the_outcome(self) -> None:
        self.assertReason(Reason.SCHEMA_INVALID, replace, self.passed, reason_codes=("X",))
        self.assertReason(Reason.SCHEMA_INVALID, replace, self.passed, outcome=Outcome.UNKNOWN)

    def test_decision_cannot_be_human(self) -> None:
        data = self.passed.to_dict() | {"decided_by": {"kind": "human", "id": "someone"}}
        self.assertReason(Reason.SCHEMA_INVALID, Decision.from_dict, data)

    def test_source_ref(self) -> None:
        data = self.notes.to_dict()
        self.assertEqual(SourceRef.from_dict(data), self.notes)
        del data["digest"]
        self.assertReason(Reason.MISSING_DIGEST, SourceRef.from_dict, data)


if __name__ == "__main__":
    unittest.main()
