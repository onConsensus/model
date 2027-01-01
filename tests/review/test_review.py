import copy
import unittest
from typing import Any

from oc.core.errors import Reason
from oc.core.interfaces import ReviewRegistry
from oc.review.ledger import ReviewLedger, append, receipt_digest
from oc.review.policy import DECISIONS, SOLE_OWNER_DISCLOSURE, Independence
from oc.review.reasons import ReviewReason as R
from oc_testing import FIXTURES, Case, read_tree, run_cli
from review.ledgers import (
    AS_OF,
    CHANGED,
    REQUIRED,
    RUN_A,
    RUN_B,
    SUBJECT,
    T0,
    T1,
    T2,
    Ledger,
    committed,
    receipt,
    study,
)


def types(ledger: Ledger, as_of: str = AS_OF, digest: str = SUBJECT) -> list[str]:
    found = ReviewLedger(ledger.document).decisions(digest, as_of)
    return [decision.decision_type for decision in found]


def codes(ledger: Ledger, as_of: str = AS_OF) -> set[str]:
    """Reason codes of the newest receipt."""
    return set(ReviewLedger(ledger.document).history(as_of)[-1].codes)


def with_author() -> Ledger:
    """A study whose author is not one of the reviewers."""
    ledger = Ledger()
    ledger.person("author", "author")
    ledger.person("editor", "editor", "release_owner")
    ledger.person("operator", "operator", "verifier")
    ledger.person("verifier", "verifier", "scientific_reviewer")
    ledger.subject(SUBJECT, T0, *REQUIRED)
    ledger.contribution("author", "author")
    return ledger.contribution("operator", "operator", RUN_A)


class Consent(Case):
    def test_editorial_approval_does_not_become_science(self) -> None:
        ledger = with_author().decide("editor", "editorial_acceptance")
        self.assertIsInstance(ReviewLedger(ledger.document), ReviewRegistry)
        self.assertEqual(types(ledger), ["editorial_acceptance"])
        states = {
            r.decision_type: r.state for r in ReviewLedger(ledger.document).requirements(AS_OF)
        }
        self.assertEqual(
            states,
            {
                "editorial_acceptance": "APPROVED",
                "replication_confirmation": "PENDING",
                "scientific_review": "PENDING",
            },
        )

    def test_a_machine_cannot_approve(self) -> None:
        ledger = with_author()
        ledger.person("ai", kind="ai", controller="editor")
        ledger.decide("ai", "editorial_acceptance")
        self.assertIn(R.REVIEW_NOT_HUMAN, codes(ledger))
        self.assertEqual(types(ledger), [])
        self.assertReason(
            R.REVIEW_NOT_HUMAN, ledger.person, "ai", "editor", at=T2, kind="ai", controller="editor"
        )

    def test_a_machine_cannot_speak_for_a_person(self) -> None:
        for source, code in (
            ({"author_type": "bot"}, R.REVIEW_BOT_COMMENT),
            ({"author_type": "app"}, R.REVIEW_BOT_COMMENT),
            ({"posted_by": "ai"}, R.REVIEW_POSTED_BY_OTHER),
            ({"edited": True}, R.REVIEW_SOURCE_EDITED),
        ):
            with self.subTest(code=code):
                ledger = with_author().decide("editor", "editorial_acceptance", source=source)
                self.assertEqual(codes(ledger), {code})
                self.assertEqual(types(ledger), [])

    def test_ambiguous_words_are_not_consent(self) -> None:
        exact = receipt("editor", "editorial_acceptance")["source"]["statement"]
        for statement in (
            "LGTM",
            "Approved.",
            "The owner approved this in our session.",
            f"> {exact}",
            f"{exact}\nif the tests pass",
            f"{exact}\n{exact}",
            exact.replace("APPROVE", "approve"),
            exact.replace("editorial_acceptance", "scientific_review"),
            exact.replace(SUBJECT, CHANGED),
            exact.replace("APPROVE", "REJECT"),
        ):
            with self.subTest(statement=statement):
                ledger = with_author().decide(
                    "editor", "editorial_acceptance", source={"statement": statement}
                )
                self.assertEqual(codes(ledger), {R.REVIEW_CONSENT_AMBIGUOUS})
                self.assertEqual(types(ledger), [])

    def test_role_must_be_held_and_fit_the_decision(self) -> None:
        held = with_author().decide("verifier", "editorial_acceptance")
        self.assertEqual(codes(held), {R.REVIEW_ROLE_NOT_PERMITTED})
        fits = with_author().decide("editor", "editorial_acceptance", role="release_owner")
        self.assertEqual(codes(fits), {R.REVIEW_ROLE_NOT_PERMITTED})


class Conflicts(Case):
    def test_author_cannot_review_their_own_work(self) -> None:
        ledger = with_author()
        ledger.contribution("editor", "author")
        ledger.decide("editor", "editorial_acceptance")
        self.assertEqual(codes(ledger), {R.REVIEW_SELF_REVIEW})

    def test_a_conflict_found_later_ends_the_approval(self) -> None:
        ledger = with_author().decide("editor", "editorial_acceptance", T1)
        ledger.contribution("editor", "author", at=T2)
        self.assertEqual(types(ledger, T1), ["editorial_acceptance"])
        self.assertEqual(types(ledger, AS_OF), [])

    def test_the_person_behind_an_ai_author_is_an_author(self) -> None:
        ledger = study().decide("fixture-owner", "editorial_acceptance")
        self.assertEqual(codes(ledger), {R.REVIEW_SELF_REVIEW})

    def test_a_second_account_is_the_same_person(self) -> None:
        ledger = with_author()
        ledger.person("author-other-account", "editor", controller="author")
        ledger.decide("author-other-account", "editorial_acceptance")
        self.assertEqual(codes(ledger), {R.REVIEW_SELF_REVIEW, R.REVIEW_ROLE_NOT_PERMITTED})

    def test_sole_owner_decision_is_a_separate_type(self) -> None:
        ledger = study().decide("fixture-owner", "editorial_sole_owner")
        self.assertEqual(types(ledger), ["editorial_sole_owner"])
        for item in ReviewLedger(ledger.document).requirements(AS_OF):
            self.assertEqual(item.state, "PENDING")

    def test_sole_owner_needs_the_disclosure_and_no_second_editor(self) -> None:
        full = receipt("fixture-owner", "editorial_sole_owner")["source"]["statement"]
        short = full.removesuffix("\n" + SOLE_OWNER_DISCLOSURE)
        ledger = study().decide(
            "fixture-owner", "editorial_sole_owner", source={"statement": short}
        )
        self.assertEqual(codes(ledger), {R.REVIEW_CONSENT_AMBIGUOUS})
        ledger = study().person("second", "editor")
        ledger.decide("fixture-owner", "editorial_sole_owner")
        self.assertEqual(codes(ledger), {R.REVIEW_SECOND_EDITOR_EXISTS})

    def test_replication_needs_another_operator_and_another_run(self) -> None:
        kind = "replication_confirmation"
        self.assertReason(R.REVIEW_SHARED_EXECUTION, with_author().assign, "operator", kind)
        for evidence, expected in (
            ([RUN_B], set()),
            ([RUN_A], {R.REVIEW_SHARED_EVIDENCE}),
            ([], {R.REVIEW_EVIDENCE_MISSING}),
        ):
            with self.subTest(expected=expected):
                ledger = with_author().assign("verifier", kind)
                ledger.decide("verifier", kind, evidence=evidence)
                self.assertEqual(codes(ledger), expected)
                self.assertEqual(types(ledger), [] if expected else [kind])

    def test_unknown_authorship_is_not_independence(self) -> None:
        ledger = Ledger().person("editor", "editor").subject()
        ledger.decide("editor", "editorial_acceptance")
        self.assertEqual(codes(ledger), {R.REVIEW_CONTRIBUTORS_UNKNOWN})

    def test_declared_conflict(self) -> None:
        ledger = with_author().decide(
            "editor", "editorial_acceptance", conflicts=["FINANCIAL_INTEREST"]
        )
        self.assertEqual(codes(ledger), {R.REVIEW_DECLARED_CONFLICT})


class Assignments(Case):
    def test_independent_decisions_need_an_assignment(self) -> None:
        ledger = with_author().decide("verifier", "scientific_review")
        self.assertEqual(codes(ledger), {R.REVIEW_NOT_ASSIGNED})

    def test_one_person_cannot_hold_two_independent_roles(self) -> None:
        ledger = with_author().assign("verifier", "scientific_review")
        self.assertReason(
            R.REVIEW_ASSIGNMENT_CONFLICT, ledger.assign, "verifier", "replication_confirmation"
        )

    def test_recusal_opens_the_place_for_someone_else(self) -> None:
        ledger = with_author().assign("verifier", "scientific_review")
        ledger.decide("verifier", "scientific_review", T1)
        self.assertEqual(types(ledger), ["scientific_review"])
        ledger.add(
            "recusal",
            T2,
            assignment_id="verifier-scientific-review",
            reason_code="FORMER_COLLEAGUE",
        )
        self.assertEqual(types(ledger, T1), ["scientific_review"])
        self.assertEqual(types(ledger), [])
        self.assertEqual(codes(ledger), {R.REVIEW_RECUSED})
        state = {r.decision_type: r for r in ReviewLedger(ledger.document).requirements(AS_OF)}
        self.assertIn(R.REVIEW_NO_ELIGIBLE_REVIEWER, state["scientific_review"].codes)

        ledger.person("newcomer", "scientific_reviewer", at=T2)
        registry = ReviewLedger(ledger.document)
        self.assertEqual(registry.eligible(SUBJECT, "scientific_review", AS_OF), ("newcomer",))
        ledger.assign("newcomer", "scientific_review", at=T2)
        ledger.decide("newcomer", "scientific_review", T2)
        self.assertEqual(types(ledger), ["scientific_review"])


class Time(Case):
    def test_stale_digest(self) -> None:
        ledger = with_author().decide("editor", "editorial_acceptance")
        ledger.subject(CHANGED, T2, "editorial_acceptance")
        self.assertEqual(types(ledger, digest=CHANGED), [])
        (item,) = ReviewLedger(ledger.document).requirements(AS_OF)
        self.assertEqual((item.state, item.subject_digest), ("PENDING", CHANGED))
        self.assertIn(R.REVIEW_SUBJECT_CHANGED, item.codes)
        # The old view stays what it was.
        old = ReviewLedger(ledger.document).requirements(T1)
        self.assertEqual(old[0].state, "APPROVED")

    def test_expiry_and_backdating(self) -> None:
        ledger = with_author().decide("editor", "editorial_acceptance", expires=T2)
        self.assertEqual(types(ledger, T1), ["editorial_acceptance"])
        self.assertEqual(types(ledger, T2), [])
        self.assertEqual(types(ledger, T0), [])
        ledger = with_author().decide("editor", "editorial_acceptance", T1, decided_at=T2)
        self.assertEqual(codes(ledger), {R.REVIEW_TIME_INVALID})

    def test_withdrawal_supersedes_without_erasing(self) -> None:
        ledger = with_author().decide("editor", "editorial_acceptance", T1)
        first = receipt_digest(receipt("editor", "editorial_acceptance", T1))
        before = copy.deepcopy(ledger.document["entries"])
        ledger.decide("editor", "editorial_acceptance", T2, outcome="WITHDRAW", supersedes=first)
        self.assertEqual(ledger.document["entries"][: len(before)], before)
        self.assertEqual(types(ledger, T1), ["editorial_acceptance"])
        self.assertEqual(types(ledger), [])
        history = ReviewLedger(ledger.document).history(AS_OF)
        self.assertEqual(history[0].codes, (R.REVIEW_SUPERSEDED,))

    def test_objection_blocks_until_the_objector_changes_it(self) -> None:
        ledger = with_author().person("editor-two", "editor")
        ledger.decide("editor", "editorial_acceptance")
        ledger.decide("editor-two", "editorial_acceptance", outcome="REJECT")
        objection = receipt_digest(receipt("editor-two", "editorial_acceptance", outcome="REJECT"))
        self.assertEqual(types(ledger), [])
        # Neither another person nor an unclear statement can remove it.
        self.assertReason(
            R.REVIEW_POSTED_BY_OTHER,
            ledger.decide,
            "editor",
            "editorial_acceptance",
            T2,
            supersedes=objection,
        )
        ledger.person("two-bot", kind="bot", controller="editor-two", at=T2)
        ledger.decide("two-bot", "editorial_acceptance", T2, supersedes=objection)
        self.assertEqual(types(ledger), [])
        ledger.decide("editor-two", "editorial_acceptance", T2, supersedes=objection)
        self.assertEqual(types(ledger), ["editorial_acceptance"] * 2)


class Log(Case):
    def test_history_cannot_be_rewritten(self) -> None:
        document = with_author().decide("editor", "editorial_acceptance").document

        def broken(change: Any) -> dict[str, Any]:
            changed = copy.deepcopy(document)
            change(changed["entries"])
            return changed

        for change in (
            lambda entries: entries.pop(1),
            lambda entries: entries.insert(0, entries.pop(1)),
            lambda entries: entries[0]["body"].update(capabilities=["editor"]),
            lambda entries: entries[-1].update(at="2025-01-01T00:00:00Z"),
        ):
            self.assertReason(R.REVIEW_LOG_BROKEN, ReviewLedger, broken(change))

    def test_references(self) -> None:
        ledger = with_author()
        self.assertReason(
            R.REVIEW_REFERENCE_UNKNOWN, ledger.decide, "nobody", "editorial_acceptance"
        )
        self.assertReason(
            R.REVIEW_REFERENCE_UNKNOWN, ledger.person, "ai", kind="ai", controller="nobody"
        )
        self.assertReason(
            Reason.DUPLICATE_ID, ledger.person, "editor", kind="human", controller="author"
        )
        self.assertReason(
            Reason.DUPLICATE_ID,
            ledger.add,
            "subject",
            subject_id="other",
            digest=SUBJECT,
            required=[],
        )
        other = {**ledger.document, "project": "another-project"}
        self.assertReason(Reason.PROJECT_MISMATCH, ReviewLedger, other)
        self.assertReason(
            Reason.SCHEMA_INVALID, append, ledger.document, "subject", T0, {"subject_id": "x"}
        )

    def test_every_decision_type_is_in_the_contract(self) -> None:
        from oc.core.schema import load_schema

        defs = load_schema("v1/review/ledger.schema.json")["$defs"]
        self.assertEqual(set(defs["decision_type"]["enum"]), set(DECISIONS))
        for kind in ("scientific_review", "replication_confirmation"):
            self.assertIs(DECISIONS[kind].independence, Independence.FULL)
            self.assertFalse(DECISIONS[kind].roles & {"editor", "release_owner"})


class CommandLine(Case):
    def test_committed_fixtures(self) -> None:
        for name, files in committed().items():
            self.assertEqual(read_tree(FIXTURES / "review" / name), files)

    def test_reviews(self) -> None:
        expected = {"complete": (0, {"APPROVED"}), "pending": (4, {"PENDING"})}
        for name, (exit_code, states) in expected.items():
            path = str(FIXTURES / "review" / name / "reviews.json")
            code, output = run_cli("reviews", path, "--as-of", AS_OF)
            self.assertEqual(code, exit_code)
            self.assertEqual({r["state"] for r in output["requirements"]}, states)
            self.assertEqual(run_cli("reviews", path, "--as-of", AS_OF), (code, output))
        self.assertIn(
            "REVIEW_NO_ELIGIBLE_REVIEWER",
            {c for r in output["requirements"] for c in r["reason_codes"]},
        )
        code, _ = run_cli("reviews", path, "--as-of", "2026-02-30T00:00:00Z")
        self.assertEqual(code, 3)


if __name__ == "__main__":
    unittest.main()
