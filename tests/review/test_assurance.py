"""Synthetic reviewer authority and receipt replay regressions."""

from oc.core.canonical import pretty
from oc.core.errors import Reason
from oc.review.ledger import ReviewLedger, receipt_digest
from oc.review.reasons import ReviewReason as R
from oc_testing import Case, run_cli
from review.ledgers import AS_OF, CHANGED, SUBJECT, T0, T1, T2, Ledger, receipt
from review.test_review import codes, types


class ControllerAuthority(Case):
    def test_intermediate_controller_role_removal_requires_new_receipt(self) -> None:
        ledger = (
            Ledger()
            .person("author", "author")
            .contribution("author", "author")
            .person("root", "editor", "research_custodian")
            .person("delegate", "editor", controller="root")
            .person("account", "editor", controller="delegate")
            .subject(SUBJECT, T0, "editorial_acceptance")
            .decide("account", "editorial_acceptance")
        )
        self.assertEqual(types(ledger, T1), ["editorial_acceptance"])
        self.assertReason(Reason.INVALID_TIMESTAMP, types, ledger, "2026-1-2T00:00:00Z")
        ledger.person("delegate", "research_custodian", at=T2, controller="root")
        self.assertEqual(types(ledger), [])
        self.assertIn(R.REVIEW_ROLE_REVOKED, codes(ledger))
        ledger.person("delegate", "editor", at="2026-01-04T00:00:00Z", controller="root")
        self.assertEqual(types(ledger), [])
        ledger.decide("account", "editorial_acceptance", at="2026-01-06T00:00:00Z")
        self.assertEqual(types(ledger), ["editorial_acceptance"])

    def test_custodian_cannot_grant_or_substitute_for_a_reviewer(self) -> None:
        ledger = Ledger().person("custodian", "research_custodian")
        for kind in ("rights_grant", "editorial_acceptance", "scientific_review"):
            with self.subTest(kind=kind):
                ledger.decide("custodian", kind)
                self.assertEqual(types(ledger), [])
                self.assertIn(R.REVIEW_ROLE_NOT_PERMITTED, codes(ledger))

    def test_expired_or_machine_replacement_does_not_clear_objection(self) -> None:
        outcome = "editorial_acceptance"
        counter = receipt_digest(receipt("objector", outcome, outcome="REJECT"))
        ledger = (
            Ledger()
            .person("author", "author")
            .contribution("author", "author")
            .person("objector", "editor")
            .person("editor", "editor")
            .subject(SUBJECT, T0, outcome)
            .decide("objector", outcome, outcome="REJECT")
            .decide("editor", outcome)
            .decide("objector", outcome, T2, supersedes=counter, expires="2026-01-04T00:00:00Z")
            .decide(
                "objector",
                outcome,
                "2026-01-05T00:00:00Z",
                supersedes=counter,
                source={"author_type": "app"},
            )
        )
        self.assertEqual(types(ledger, T2), [outcome, outcome])
        self.assertEqual(types(ledger), [])
        self.assertEqual(ReviewLedger(ledger.document).requirements(AS_OF)[0].state, "REJECTED")
        ledger.decide(
            "objector", outcome, "2026-01-06T00:00:00Z", supersedes=counter, outcome="WITHDRAW"
        )
        self.assertEqual(types(ledger), [outcome])


class SourceEvidence(Case):
    def test_captured_permalink_cannot_be_replayed_on_changed_artifact(self) -> None:
        first = {"posted_at": T1}
        ledger = (
            Ledger()
            .person("author", "author")
            .contribution("author", "author")
            .person("editor", "editor")
            .subject(SUBJECT, T0, "editorial_acceptance")
            .decide("editor", "editorial_acceptance", source=first)
            .subject(CHANGED, T2, "editorial_acceptance")
            .contribution("author", "author", digest=CHANGED, at=T2)
            .decide(
                "editor",
                "editorial_acceptance",
                T2,
                subject_digest=CHANGED,
                source={"posted_at": T2},
            )
        )
        self.assertEqual(types(ledger, T1), ["editorial_acceptance"])
        self.assertEqual(types(ledger), [])
        self.assertEqual(types(ledger, digest=CHANGED), [])
        self.assertIn(R.REVIEW_SOURCE_REUSED, codes(ledger))
        ledger.decide(
            "editor",
            "editorial_acceptance",
            "2026-01-04T00:00:00Z",
            subject_digest=CHANGED,
            source={"permalink": "https://example.invalid/comment/2", "posted_at": T1},
        )
        self.assertIn(R.REVIEW_TIME_INVALID, codes(ledger))
        self.assertEqual(types(ledger, digest=CHANGED), [])

    def test_audit_carries_exact_subject_and_no_private_source_fields(self) -> None:
        ledger = (
            Ledger()
            .person("author", "author")
            .contribution("author", "author")
            .person("fictional-editor", "editor")
            .decide("fictional-editor", "editorial_acceptance", source={"posted_at": T1})
        )
        location = self.tempdir() / "synthetic.json"
        location.write_text(pretty(ledger.document))
        code, report = run_cli(
            "reviews", str(location), "--as-of", AS_OF, "--subject-digest", SUBJECT
        )
        self.assertEqual((code, report["subject_digest"]), (4, SUBJECT))
        self.assertTrue(report["receipts"][0]["effective_approval"])
        self.assertNotIn("fictional-editor", pretty(report))
        self.assertNotIn("example.invalid", pretty(report))
        code, report = run_cli(
            "reviews", str(location), "--as-of", AS_OF, "--subject-digest", CHANGED
        )
        self.assertEqual((code, report["receipts"]), (4, []))
