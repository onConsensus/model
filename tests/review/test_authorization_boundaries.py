import copy

from oc.core.canonical import digest_bytes, pretty
from oc.review.ledger import ReviewLedger, new_ledger, receipt_digest
from oc.review.reasons import ReviewReason as R
from oc_testing import Case, run_cli
from review.ledgers import AS_OF, CHANGED, RUN_B, SUBJECT, T1, T2, Ledger, receipt, study
from review.test_review import codes, types, with_author


class Revocation(Case):
    def test_a_clear_unlinked_withdrawal_only_ends_the_original_persons_approval(self) -> None:
        ledger = with_author().person("editor-two", "editor")
        ledger.decide("editor", "editorial_acceptance", T1)
        ledger.decide("editor-two", "editorial_acceptance", T1)
        ledger.decide("editor", "editorial_acceptance", T2, outcome="WITHDRAW")
        read = ReviewLedger(ledger.document)
        self.assertEqual(len(read.decisions(SUBJECT, T1)), 2)
        self.assertEqual(
            [entry.identity_ref for entry in read.decisions(SUBJECT, AS_OF)], ["editor-two"]
        )
        self.assertIn(R.REVIEW_SUPERSEDED, read.history(AS_OF)[0].codes)
        self.assertEqual(read.history(AS_OF)[-1].codes, ())

    def test_withdrawal_without_a_prior_decision_is_explained(self) -> None:
        ledger = with_author().decide("editor", "editorial_acceptance", outcome="WITHDRAW")
        self.assertEqual(codes(ledger), {R.REVIEW_WITHDRAWAL_NO_TARGET})

    def test_a_bot_cannot_suspend_an_approval_using_an_explicit_link(self) -> None:
        first = receipt_digest(receipt("editor", "editorial_acceptance", T1))
        ledger = with_author().person("editor-bot", kind="bot", controller="editor")
        ledger.decide("editor", "editorial_acceptance", T1)
        ledger.decide(
            "editor-bot",
            "editorial_acceptance",
            T2,
            outcome="WITHDRAW",
            supersedes=first,
        )
        self.assertEqual(types(ledger), ["editorial_acceptance"])
        self.assertIn(R.REVIEW_NOT_HUMAN, codes(ledger))

    def test_role_revocation_and_revision_change_apply_to_registry_decisions(self) -> None:
        before = with_author().decide("editor", "editorial_acceptance", T1)
        before.person("editor", at=T2)
        self.assertEqual(types(before, T1), ["editorial_acceptance"])
        self.assertEqual(types(before), [])
        self.assertIn(R.REVIEW_ROLE_REVOKED, codes(before))
        before.person("editor", "editor", "release_owner", at=AS_OF)
        self.assertEqual(types(before), [])
        self.assertIn(R.REVIEW_ROLE_REVOKED, codes(before))

        revised = with_author().decide("editor", "editorial_acceptance", T1)
        revised.subject(CHANGED, T2, "editorial_acceptance")
        self.assertEqual(types(revised), [])
        self.assertIn(R.REVIEW_SUBJECT_CHANGED, codes(revised))
        revised.subject(SUBJECT, AS_OF, "editorial_acceptance")
        self.assertEqual(types(revised), [])

    def test_subject_recorded_later_does_not_change_an_earlier_query(self) -> None:
        ledger = with_author().decide("editor", "rights_grant", T1, subject_digest=CHANGED)
        ledger.subject(CHANGED, T2, "rights_grant")
        read = ReviewLedger(ledger.document)
        self.assertEqual(len(read.decisions(CHANGED, T1)), 1)
        self.assertEqual(read.decisions(CHANGED, T2), ())

    def test_a_ledger_snapshot_and_its_report_cannot_be_mutated_by_callers(self) -> None:
        document = with_author().decide("editor", "editorial_acceptance").document
        read = ReviewLedger(document)
        document["entries"][-1]["body"]["outcome"] = "WITHDRAW"
        read.history(AS_OF)[0].receipt["source"]["edited"] = True
        self.assertEqual(len(read.decisions(SUBJECT, AS_OF)), 1)


class IdentityAndAssignment(Case):
    def test_transitive_aliases_cannot_claim_independence(self) -> None:
        ledger = with_author().person("alias", controller="author")
        ledger.person("alias-two", "editor", controller="alias")
        ledger.decide("alias-two", "editorial_acceptance")
        self.assertEqual(codes(ledger), {R.REVIEW_SELF_REVIEW, R.REVIEW_ROLE_NOT_PERMITTED})

    def test_later_role_or_assignment_does_not_authorize_an_earlier_decision(self) -> None:
        ledger = with_author().person("new-editor", "editor", at=T2)
        ledger.decide("new-editor", "editorial_acceptance", T2, decided_at=T1)
        self.assertIn(R.REVIEW_NOT_HUMAN, codes(ledger))
        ledger = study().assign("fixture-verifier", "replication_confirmation", T2)
        ledger.decide(
            "fixture-verifier",
            "replication_confirmation",
            T2,
            decided_at=T1,
            evidence=[RUN_B],
        )
        self.assertIn(R.REVIEW_NOT_ASSIGNED, codes(ledger))
        self.assertEqual(types(ledger), [])

    def test_sole_editor_must_also_be_the_release_owner(self) -> None:
        ledger = Ledger().person("editor", "editor").decide("editor", "editorial_sole_owner")
        self.assertIn(R.REVIEW_ROLE_NOT_PERMITTED, codes(ledger))
        self.assertEqual(types(ledger), [])

    def test_operation_scope_does_not_upgrade_to_supervised_use(self) -> None:
        ledger = Ledger().person("operator", "operator")
        ledger.decide("operator", "generation_activation")
        ledger.decide("operator", "supervised_use")
        self.assertEqual(types(ledger), ["generation_activation"])
        self.assertIn(
            R.REVIEW_ROLE_NOT_PERMITTED, ReviewLedger(ledger.document).history(AS_OF)[1].codes
        )


class LedgerCommand(Case):
    def test_pin_detects_tail_truncation_and_report_hides_receipt_text(self) -> None:
        ledger = with_author().decide("editor", "editorial_acceptance", T1)
        ledger.decide("editor", "editorial_acceptance", T2, outcome="WITHDRAW")
        head = ReviewLedger(ledger.document).head
        assert head is not None
        trimmed = copy.deepcopy(ledger.document)
        trimmed["entries"].pop()
        self.assertReason(R.REVIEW_LOG_BROKEN, ReviewLedger, trimmed, expected_head=head)
        path = self.tempdir() / "reviews.json"
        path.write_text(pretty(ledger.document))
        args = ("reviews", str(path), "--as-of", AS_OF, "--head", head)
        code, report = run_cli(*args)
        self.assertEqual((code, report["ledger_head"]), (4, head))
        self.assertNotIn("https:", str(report))
        self.assertNotIn("oc-decision:", str(report))
        self.assertEqual(run_cli(*args), (code, report))

    def test_empty_ledger_returns_no_decision(self) -> None:
        path = self.tempdir() / "reviews.json"
        path.write_text(pretty(new_ledger()))
        code, report = run_cli("reviews", str(path), "--as-of", AS_OF)
        self.assertEqual((code, report["requirements"]), (4, []))
        self.assertIsNone(report["ledger_head"])
        path.write_text(pretty(with_author().document))
        code, report = run_cli(
            "reviews", str(path), "--as-of", AS_OF, "--head", digest_bytes(b"wrong")
        )
        self.assertEqual((code, report["error"]["code"]), (3, R.REVIEW_LOG_BROKEN))
