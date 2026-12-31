from __future__ import annotations

import copy
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from oc.core.canonical import digest_bytes, pretty
from oc.core.errors import Reason
from oc.core.schema import validate
from oc.recovery.assessment import coverage
from oc.recovery.drive import DriveRevision, captured_revisions, stage_drive
from oc.recovery.migration import profile_delta
from oc.recovery.reasons import RecoveryReason as R
from oc.recovery.reconcile import dry_run
from oc.recovery.records import Domain, classify
from oc.recovery.state import PrivateState
from oc.review.ledger import ReviewLedger
from oc_testing import read_tree, run_cli
from recovery.exports import AS_OF, evidence, export, newer, profile, resource
from recovery.lifecycle_cases import ROOT, examples, fixture
from recovery.test_ingestion import Drive, MockDrive
from recovery.test_recovery import Recovery, reviews


class History(Recovery):
    def test_conflicting_results_never_become_alias_duplicates(self):
        a = resource(
            "FIX-A", Link="https://example.invalid/one", Statement="One", Result="Increase"
        )
        b = a | {"Fixture ID": "FIX-B", "Other names": "FIX-A", "Result": "Decrease"}
        report = self.run_rows([a, b])
        for row in report["rows"]:
            self.assertRow(row, "pending", R.RECOVERY_ALIAS_CONFLICT)
        other = b | {"Other names": ""}
        report = self.run_rows([a, other])
        for row in report["rows"]:
            self.assertRow(row, "pending", R.RECOVERY_RESULT_CONFLICT)

    def test_stale_and_conflicting_revisions_are_held_before_joining(self):
        first = self.run_rows([resource("FIX-A")], **newer())
        stale = self.run_rows([resource("FIX-B", Corrects="FIX-A")], previous=[first])
        self.assertIn(R.RECOVERY_EXPORT_STALE, stale["register_codes"])
        self.assertEqual(stale["rows"][0]["record_id"], "")
        conflict = self.run_rows([resource("FIX-B")], previous=[first], **newer())
        self.assertIn(R.RECOVERY_REVISION_CONFLICT, conflict["register_codes"])
        self.assertEqual(conflict["status"], "PENDING_REGISTER_LOOKUP")
        restored = self.run_rows([resource("FIX-A")], previous=[first], **newer())
        self.assertEqual(restored["resources"]["duplicate"], 1)

    def test_fuzzy_titles_supply_review_hints_in_either_input_order(self):
        a = resource("FIX-A", Title="Replicated ledger timing baseline", Type="lead")
        b = resource("FIX-B", Title="Replicated ledger timing baseline verification", Type="lead")
        for rows in ([a, b], [b, a]):
            report = self.run_rows(rows)
            self.assertEqual(report["resources"]["candidate"], 0)
            for item in report["rows"]:
                self.assertRow(item, "pending", R.RECOVERY_METADATA_NEAR_MATCH)

    def test_shared_alias_is_not_authority_to_merge(self):
        a = resource(
            "FIX-A", Link="https://example.invalid/same", Statement="Same", Other_names="FIX-X"
        )
        b = a | {"Fixture ID": "FIX-B"}
        report = self.run_rows([a, b])
        for row in report["rows"]:
            self.assertRow(row, "pending", R.RECOVERY_ALIAS_CONFLICT)

    def test_partial_or_malformed_source_quality_is_explicit(self):
        study = resource(
            "FIX-A",
            Topic="AI",
            Result="Attempted FIX-EV-1.",
            Link="https://user:password@example.invalid/credential",
        )
        report = self.run_rows([study], [evidence("FIX-EV-1", "FIX-A")])
        self.assertEqual(report["rows"][0]["assessment"]["source_quality"], "INVALID_DECLARATION")
        self.assertEqual(
            report["rows"][0]["relationships"],
            [{"record_id": "FIX-EV-1", "relation": "cites_evidence", "tab": "evidence"}],
        )
        self.assertIn(Domain.AI, classify("An LLM and public key use different workflows"))
        self.assertIn(
            Domain.CRYPTOGRAPHY, classify("An LLM and public key use different workflows")
        )
        counts = coverage(report)
        validate(counts, "v1/recovery/coverage.schema.json")
        self.assertIsNone(counts["verified_sources"])
        self.assertNotIn("credential", pretty(counts))
        self.assertNotIn("FIX-", pretty(counts))

    def test_nul_csv_and_forged_historical_batch_are_refused(self):
        batch, tables = export([resource("FIX-A")], [])
        bad = tables["resources"] + b"\0"
        batch["resources"]["digest"] = digest_bytes(bad)
        self.assertReason(
            Reason.SCHEMA_INVALID,
            dry_run,
            batch,
            tables | {"resources": bad},
            profile(),
            reviews(),
            AS_OF,
        )
        misleading = self.run_rows([resource("FIX-C")])
        misleading["source"]["file_revision"] = "invented-different"
        fresh, data = export([resource("FIX-A")], [], **newer())
        self.assertReason(
            R.RECOVERY_STATE_DAMAGED,
            dry_run,
            fresh,
            data,
            profile(),
            reviews(),
            AS_OF,
            [misleading],
        )

    def test_interrupted_publish_remains_safe_to_retry(self):
        state = PrivateState(self.tempdir() / "scratch")
        report = self.run_rows([resource("FIX-1")])
        with state.lock(), patch.object(Path, "hardlink_to", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                state.save(report)
        self.assertEqual(state.reports(), [])
        with state.lock():
            state.save(report)
        self.assertEqual(state.reports(), [report])


class Migration(Recovery):
    def test_confirmed_rename_and_reorder_preserve_id_and_change_plan(self):
        old, new, past, before, current, after, ledger = examples()
        confirmed = ReviewLedger(ledger)
        first = dry_run(past, before, old, confirmed, AS_OF)
        plan = dry_run(
            current, after, new, confirmed, AS_OF, [first], previous_profile=old, include_plan=True
        )
        self.assertEqual(plan["status"], "DRY_RUN")
        self.assertEqual(plan["migration"]["status"], "MAPPABLE")
        self.assertEqual(plan["resources"]["duplicate"], 1)
        self.assertEqual(plan["rows"][0]["record_id"], first["rows"][0]["record_id"])
        self.assertEqual(plan["rows"][0]["mapped_digest"], first["rows"][0]["mapped_digest"])
        self.assertNotEqual(plan["rows"][0]["raw_digest"], first["rows"][0]["raw_digest"])
        self.assertEqual(plan["sync_plan"]["counts"], {"UNCHANGED": 1, "UNOBSERVED": 1})
        self.assertEqual(plan["sync_plan"]["actions"][0]["record_id"], "FIX-ARCHIVE")
        self.assertEqual(
            plan,
            dry_run(
                current,
                after,
                new,
                confirmed,
                AS_OF,
                [first],
                previous_profile=old,
                include_plan=True,
            ),
        )
        self.assertEqual(coverage(plan)["domains"][0]["coverage"], "VERIFICATION_MISSING")

    def test_unconfirmed_or_incompatible_previous_schema_cannot_join(self):
        old, new, past, before, current, after, _ = examples()
        prior = dry_run(past, before, old, reviews(old), AS_OF)
        blocked = dry_run(
            current,
            after,
            new,
            reviews(new),
            AS_OF,
            [prior],
            previous_profile=old,
            include_plan=True,
        )
        self.assertIn(R.RECOVERY_MIGRATION_UNVERIFIED, blocked["register_codes"])
        self.assertEqual(blocked["sync_plan"]["status"], "NO_DECISION")
        wrong = copy.deepcopy(new)
        wrong["resources"]["roles"]["title"] = "Notes"
        self.assertEqual(profile_delta(old, wrong)["status"], "INCOMPATIBLE")

    def test_committed_fixture_and_safe_cli_plan_replay(self):
        self.assertEqual(read_tree(ROOT), fixture())
        state = self.tempdir() / "state"
        a, b = ROOT / "earlier", ROOT / "later"
        code, _ = run_cli(
            "recover",
            str(a),
            "--profile",
            str(a / "profile.json"),
            "--reviews",
            str(a / "reviews.json"),
            "--as-of",
            AS_OF,
            "--state",
            str(state),
        )
        self.assertEqual(code, 0)
        args = (
            "recover",
            str(b),
            "--profile",
            str(b / "profile.json"),
            "--reviews",
            str(b / "reviews.json"),
            "--as-of",
            AS_OF,
            "--coverage",
            "--plan",
            "--previous-profile",
            str(a / "profile.json"),
        )
        code, output = run_cli(*args, "--state", str(state))
        self.assertEqual(code, 0)
        self.assertEqual(output["sync_plan"]["counts"], {"UNCHANGED": 1, "UNOBSERVED": 1})
        self.assertNotIn("FIX-", pretty(output))
        self.assertEqual(len(PrivateState(state).reports()), 2)


class VersionHistory(Drive):
    def test_version_read_checks_capture_and_refuses_alternate_content(self):
        connector = MockDrive(self.snapshot)
        staged = self.stage(connector)
        pin = DriveRevision(
            self.snapshot.file_id,
            self.snapshot.revision,
            self.snapshot.exported_at,
            staged.capture_digest,
        )
        with patch.object(
            connector, "captured_revisions", return_value=[pin], create=True
        ) as calls:
            self.assertReason(
                R.RECOVERY_REGISTER_UNCONFIRMED,
                captured_revisions,
                connector,
                profile(),
                None,
                AS_OF,
            )
            calls.assert_not_called()
            self.assertEqual(captured_revisions(connector, profile(), reviews(), AS_OF), (pin,))
            calls.assert_called_once_with(pin.file_id)
        self.assertEqual(
            stage_drive(connector, profile(), reviews(), AS_OF, pin.revision, expected=pin), staged
        )
        forged = replace(pin, capture_digest=digest_bytes(b"other capture"))
        self.assertReason(
            R.RECOVERY_REVISION_CONFLICT,
            stage_drive,
            connector,
            profile(),
            reviews(),
            AS_OF,
            pin.revision,
            expected=forged,
        )
        with patch.object(connector, "captured_revisions", return_value=[pin, forged], create=True):
            self.assertReason(
                R.RECOVERY_REVISION_CONFLICT,
                captured_revisions,
                connector,
                profile(),
                reviews(),
                AS_OF,
            )
