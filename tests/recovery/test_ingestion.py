import json
from dataclasses import replace
from typing import Any

from oc.core.canonical import digest_bytes, digest_object
from oc.core.errors import Reason
from oc.recovery.drive import DriveSheet, DriveSnapshot, stage_drive
from oc.recovery.reasons import RecoveryReason as R
from oc.recovery.reconcile import dry_run, receipt
from oc.recovery.register import profile_digest
from oc.recovery.state import PrivateState
from oc.review.ledger import ReviewLedger
from oc_testing import Case, run_cli, write_tree
from recovery.exports import (
    AS_OF,
    CLEAN,
    MIXED,
    committed,
    evidence,
    export,
    newer,
    profile,
    resource,
)
from recovery.test_recovery import Recovery, reviews
from review.ledgers import Ledger


class Authority(Recovery):
    def test_only_the_named_custodian_can_confirm(self) -> None:
        described = profile()
        ledger = (
            Ledger()
            .person("fixture-other", "release_owner")
            .decide(
                "fixture-other", "register_confirmation", subject_digest=profile_digest(described)
            )
        )
        batch, tables = export(*CLEAN)
        confirmed_by_other = ReviewLedger(ledger.document)
        report = dry_run(batch, tables, described, confirmed_by_other, AS_OF)
        self.assertEqual(report["status"], "PENDING_REGISTER_LOOKUP")
        self.assertEqual(report["resources"]["candidate"], 0)
        self.assertEqual(report["register_codes"], [R.RECOVERY_REGISTER_UNCONFIRMED])

    def test_wrong_unidentified_or_future_tabs_block_the_whole_export(self) -> None:
        batch, tables = export(*CLEAN)
        unidentified = {
            key: value for key, value in batch["resources"].items() if key != "sheet_id"
        }
        changes = (
            ({"resources": unidentified}, R.RECOVERY_SHEET_ID_UNVERIFIED),
            (
                {"resources": unidentified | {"sheet_id": "fixture-other"}},
                R.RECOVERY_SHEET_ID_MISMATCH,
            ),
            ({"exported_at": "2026-01-16T00:00:00Z"}, R.RECOVERY_EXPORT_IN_FUTURE),
        )
        for change, code in changes:
            with self.subTest(code=code):
                report = dry_run(batch | change, tables, profile(), reviews(), AS_OF)
                self.assertEqual(report["status"], "PENDING_REGISTER_LOOKUP")
                self.assertEqual(report["register_codes"], [code])
                self.assertEqual(report["evidence"]["pending"], 2)
                self.assertTrue(all(not row["record_id"] for row in report["rows"]))

    def test_discovery_checks_actual_header_and_payload(self) -> None:
        root = self.tempdir()
        files = committed()["clean"]
        manifest = json.loads(files["batch.json"])
        moved = files["resources.csv"].replace(b"Fixture ID,Other names", b"Other names,Fixture ID")
        manifest["resources"]["digest"] = digest_bytes(moved)
        write_tree(
            root, files | {"resources.csv": moved, "batch.json": json.dumps(manifest).encode()}
        )
        args = (
            "register",
            str(root / "batch.json"),
            "--profile",
            str(root / "profile.json"),
            "--reviews",
            str(root / "reviews.json"),
            "--as-of",
            AS_OF,
        )
        code, result = run_cli(*args)
        self.assertEqual(code, 4)
        self.assertEqual(result["candidates"], [[R.RECOVERY_SCHEMA_MISMATCH]])
        recover = ("recover", str(root), *args[2:])
        _, missing = run_cli(*recover)
        self.assertEqual(missing["evidence"]["candidate"], 0)
        (root / "resources.csv").write_bytes(moved + b"\n")
        code, error = run_cli(*args)
        self.assertEqual(code, 3)
        self.assertEqual(error["error"]["code"], Reason.DIGEST_MISMATCH)


class EvidenceAndHistory(Recovery):
    def test_evidence_under_another_owner_cannot_support_a_study(self) -> None:
        study = resource("FIX-1", Result="See FIX-EV-1.")
        other = resource("FIX-2")
        report = self.run_rows([study, other], [evidence("FIX-EV-1", "FIX-2")])
        self.assertRow(report["rows"][0], "pending", R.RECOVERY_EVIDENCE_OWNER_MISMATCH)
        self.assertRow(report["rows"][2], "candidate")
        known = self.run_rows([other], [evidence("FIX-EV-1", "FIX-2")])
        report = self.run_rows([study], previous=[known], **newer())
        self.assertRow(report["rows"][0], "pending", R.RECOVERY_EVIDENCE_OWNER_MISMATCH)

    def test_conflicted_evidence_quarantines_dependent_study_and_correction(self) -> None:
        report = self.run_rows(
            [resource("FIX-1", Result="See FIX-EV-1."), resource("FIX-2", Corrects="FIX-1")],
            [evidence("FIX-EV-1", "FIX-1"), evidence("FIX-EV-1", "FIX-1", Result="Other")],
        )
        for row in report["rows"][:2]:
            self.assertRow(row, "pending", R.RECOVERY_TARGET_PENDING)
        for row in report["rows"][2:]:
            self.assertRow(row, "pending", R.RECOVERY_ID_COLLISION)

    def test_aliases_are_traced_and_conflicting_aliases_are_quarantined(self) -> None:
        aliases = resource("FIX-1", Other_names="FIX-A;FIX-B", Result="See FIX-EV-1.")
        report = self.run_rows([aliases], [evidence("FIX-EV-1", "FIX-B")])
        self.assertEqual([r["disposition"] for r in report["rows"]], ["candidate", "candidate"])
        confused = self.run_rows([aliases | {"Result": ""}, resource("FIX-2", Other_names="FIX-A")])
        for row in confused["rows"]:
            self.assertRow(row, "pending", R.RECOVERY_ALIAS_CONFLICT)

    def test_alias_duplicate_cannot_clear_a_pending_source(self) -> None:
        source = {
            "Link": "https://example.invalid/fixture",
            "Statement": "One synthetic result",
        }
        report = self.run_rows(
            [
                resource("FIX-1", Other_names="FIX-A", State="disputed", **source),
                resource("FIX-A", **source),
            ],
            [evidence("FIX-EV-1", "FIX-A")],
        )
        self.assertRow(report["rows"][0], "pending", R.RECOVERY_DISPUTED)
        for row in report["rows"][1:]:
            self.assertEqual(row["disposition"], "pending")
            self.assertIn(R.RECOVERY_TARGET_PENDING, row["reason_codes"])

    def test_pending_or_future_history_cannot_supply_a_join(self) -> None:
        batch, tables = export(*CLEAN)
        unconfirmed = dry_run(batch, tables, profile(), None, AS_OF)
        future = dry_run(batch, tables, profile(), reviews(), "2026-01-17T00:00:00Z")
        for history in ([unconfirmed], [future]):
            later = self.run_rows([resource("FIX-4", Corrects="FIX-1")], previous=history)
            self.assertRow(later["rows"][0], "pending", R.RECOVERY_CORRECTION_BROKEN)

    def test_changed_identifier_remains_held_in_later_batches(self) -> None:
        first = self.run_rows([resource("FIX-1")])
        changed = self.run_rows([resource("FIX-1", Notes="different")], previous=[first], **newer())
        later = self.run_rows(
            [resource("FIX-2", Corrects="FIX-1")], previous=[first, changed], **newer(3)
        )
        self.assertRow(later["rows"][0], "pending", R.RECOVERY_TARGET_PENDING)

    def test_staged_metadata_and_readiness_stay_private(self) -> None:
        batch, tables = export(*MIXED)
        report = dry_run(batch, tables, profile(), reviews(), AS_OF)
        self.assertEqual(report, dry_run(batch, tables, profile(), reviews(), AS_OF))
        study, lead, release = report["rows"][:3]
        self.assertEqual(study["historical_study"]["domains"], ["consensus", "distributed_systems"])
        self.assertEqual(
            lead["research_resource"]["domains"], ["cryptography", "governance", "mathematics"]
        )
        self.assertEqual(release["destination"], "release_receipts")
        self.assertEqual(study["historical_study"]["source"]["revision"], "r1")
        self.assertEqual(report["rows"][8]["scientific_evidence"]["resource_id"], "FIX-1")
        self.assertEqual(
            report["source"]["sheets"]["resources"],
            {
                "id": "fixture-tab-resources",
                "digest": digest_bytes(tables["resources"]),
                "header_digest": digest_object(
                    "recovery.header", profile()["resources"]["columns"]
                ),
            },
        )
        for row in report["rows"]:
            for purpose in ("retrieval", "training"):
                self.assertEqual(row["readiness"][purpose]["status"], "BLOCKED")
                self.assertIn(
                    R.RECOVERY_READBACK_UNVERIFIED, row["readiness"][purpose]["reason_codes"]
                )
        for private in ("FIX-EV-", "fixture-tab", "historical_study", "readiness"):
            self.assertNotIn(private, json.dumps(receipt(report)))

    def test_malformed_declared_digest_is_held(self) -> None:
        report = self.run_rows([resource("FIX-1") | {"SHA-256": "not-a-digest"}])
        row = report["rows"][0]
        self.assertRow(row, "pending", R.RECOVERY_SOURCE_DIGEST_INVALID)
        self.assertEqual(row["historical_study"]["source"]["declared_digest"], "not-a-digest")


class MockDrive:
    def __init__(self, snapshot: DriveSnapshot | None):
        self.snapshot = snapshot
        self.calls: list[tuple[str, str]] = []

    def export_revision(self, file_id: str, revision: str) -> DriveSnapshot | None:
        self.calls.append((file_id, revision))
        return self.snapshot


class Drive(Case):
    def setUp(self) -> None:
        batch, tables = export(*CLEAN)
        self.snapshot = DriveSnapshot(
            file_id=batch["register_id"],
            file_name=batch["file"]["name"],
            revision=batch["file"]["revision"],
            project=batch["project"],
            custodian_ref=batch["custodian_ref"],
            register_version=batch["register_version"],
            exported_at=batch["exported_at"],
            resources=DriveSheet("fixture-tab-resources", "Resources", tables["resources"]),
            evidence=DriveSheet("fixture-tab-evidence", "Evidence", tables["evidence"]),
        )

    def stage(self, connector: MockDrive) -> Any:
        return stage_drive(connector, profile(), reviews(), AS_OF, self.snapshot.revision)

    def test_only_reads_one_pinned_revision_after_confirmation(self) -> None:
        connector = MockDrive(self.snapshot)
        self.assertReason(
            R.RECOVERY_REGISTER_UNCONFIRMED,
            stage_drive,
            connector,
            profile(),
            None,
            AS_OF,
            self.snapshot.revision,
        )
        self.assertEqual(connector.calls, [])
        staged = self.stage(connector)
        self.assertEqual(connector.calls, [(self.snapshot.file_id, self.snapshot.revision)])
        report = dry_run(staged.batch, staged.tables, profile(), reviews(), AS_OF)
        self.assertEqual(report["status"], "DRY_RUN")
        self.assertEqual(report["resources"]["candidate"], 3)
        self.assertIsNone(report["last_readback"])
        self.assertEqual(staged, self.stage(MockDrive(self.snapshot)))

    def test_missing_stale_and_wrong_drive_snapshots_are_refused(self) -> None:
        for snapshot, code in (
            (None, Reason.SOURCE_MISSING),
            (replace(self.snapshot, revision="fixture-stale"), R.RECOVERY_VERSION_MISMATCH),
            (replace(self.snapshot, project="other-programme"), R.RECOVERY_CROSS_PROJECT),
            (replace(self.snapshot, evidence=None), R.RECOVERY_SHEET_MISSING),
            (
                replace(self.snapshot, resources=DriveSheet("wrong-id", "Resources", b"")),
                R.RECOVERY_SHEET_ID_MISMATCH,
            ),
            (
                replace(
                    self.snapshot,
                    resources=DriveSheet("fixture-tab-resources", "Resources", b"wrong"),
                ),
                R.RECOVERY_SCHEMA_MISMATCH,
            ),
        ):
            with self.subTest(code=code):
                self.assertReason(code, self.stage, MockDrive(snapshot))


class PrivateReview(Recovery):
    def test_state_refuses_public_directory_and_linked_report(self) -> None:
        public = self.tempdir() / "state"
        public.mkdir()
        public.chmod(0o755)
        self.assertReason(R.RECOVERY_STATE_UNSAFE, PrivateState, public)
        folder = self.tempdir() / "state"
        state = PrivateState(folder)
        state.save(self.run_rows(*CLEAN))
        (saved,) = folder.glob("*.json")
        other = saved.with_suffix(".bak")
        saved.rename(other)
        saved.symlink_to(other)
        self.assertReason(R.RECOVERY_STATE_DAMAGED, state.reports)
