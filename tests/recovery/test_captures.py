"""Retained exports anchored to invented document, revision and review pins."""

from __future__ import annotations

from unittest.mock import patch

from oc.core.canonical import digest_bytes, pretty
from oc.core.errors import Reason
from oc.core.paths import read_verified
from oc.recovery.captures import stage_retained
from oc.recovery.reasons import RecoveryReason as R
from oc_testing import Case, run_cli, write_tree
from recovery import test_ingestion as ingestion
from recovery.exports import AS_OF, CLEAN, confirmation, export, profile
from recovery.test_recovery import reviews


class Captures(Case):
    def setUp(self) -> None:
        self.folder = self.tempdir()
        fixture = ingestion.Drive()
        fixture.setUp()
        staged = fixture.stage(ingestion.MockDrive(fixture.snapshot))
        batch, tables = export(*CLEAN)
        self.batch = batch
        self.revision = batch["file"]["revision"]
        batch_bytes = pretty(batch).encode()
        self.inventory = {
            "schema_version": "1.0",
            "file_id": batch["register_id"],
            "captures": [
                {
                    "revision": self.revision,
                    "exported_at": batch["exported_at"],
                    "capture_digest": staged.capture_digest,
                    "batch_path": "pinned/batch.json",
                    "batch_digest": digest_bytes(batch_bytes),
                }
            ],
        }
        write_tree(
            self.folder,
            {"pinned/batch.json": batch_bytes}
            | {f"pinned/{batch[tab]['path']}": data for tab, data in tables.items()},
        )
        self.pin = self.write_inventory()

    def write_inventory(self) -> str:
        data = pretty(self.inventory).encode()
        (self.folder / "inventory.json").write_bytes(data)
        return digest_bytes(data)

    def test_exact_capture_and_replay_through_cli(self) -> None:
        write_tree(
            self.folder,
            {
                "profile.json": pretty(profile()).encode(),
                "reviews.json": pretty(confirmation(profile()).document).encode(),
            },
        )
        result = stage_retained(self.folder, self.pin, profile(), reviews(), AS_OF, self.revision)
        self.assertEqual(result.capture_digest, self.inventory["captures"][0]["capture_digest"])
        args = (
            "recover-capture",
            str(self.folder),
            "--inventory-digest",
            self.pin,
            "--revision",
            self.revision,
            "--profile",
            str(self.folder / "profile.json"),
            "--reviews",
            str(self.folder / "reviews.json"),
            "--as-of",
            AS_OF,
        )
        code, report = run_cli(*args)
        self.assertEqual(run_cli(*args), (code, report))
        self.assertEqual(code, 0)
        self.assertEqual(report["capture_digest"], result.capture_digest)
        self.assertEqual(report["resources"]["candidate"], 3)
        self.assertIsNone(report["last_readback"])
        self.assertFalse(report["written"])
        self.assertNotIn("FIX-EV", pretty(report))

    def test_unconfirmed_foreign_or_missing_revision_reads_no_payload(self) -> None:
        with patch("oc.recovery.captures.read_verified", wraps=read_verified) as reader:
            self.assertReason(
                R.RECOVERY_REGISTER_UNCONFIRMED,
                stage_retained,
                self.folder,
                self.pin,
                profile(),
                None,
                AS_OF,
                self.revision,
            )
            reader.assert_not_called()
            self.assertReason(
                Reason.SOURCE_MISSING,
                stage_retained,
                self.folder,
                self.pin,
                profile(),
                reviews(),
                AS_OF,
                "not-captured",
            )
            self.assertEqual([call.args[1] for call in reader.call_args_list], ["inventory.json"])
            self.inventory["file_id"] = "different-register"
            self.assertReason(
                R.RECOVERY_REGISTER_MISMATCH,
                stage_retained,
                self.folder,
                self.write_inventory(),
                profile(),
                reviews(),
                AS_OF,
                self.revision,
            )

    def test_changed_inventory_and_changed_sheet_are_refused(self) -> None:
        raw = (self.folder / "inventory.json").read_bytes()
        (self.folder / "inventory.json").write_bytes(raw + b"\n")
        self.assertReason(
            Reason.DIGEST_MISMATCH,
            stage_retained,
            self.folder,
            self.pin,
            profile(),
            reviews(),
            AS_OF,
            self.revision,
        )
        self.write_inventory()
        sheet = self.folder / "pinned" / self.batch["resources"]["path"]
        sheet.write_bytes(sheet.read_bytes() + b"tampered\n")
        self.assertReason(
            Reason.DIGEST_MISMATCH,
            stage_retained,
            self.folder,
            self.pin,
            profile(),
            reviews(),
            AS_OF,
            self.revision,
        )

    def test_duplicate_revision_and_symlink_are_refused(self) -> None:
        self.inventory["captures"] *= 2
        self.assertReason(
            R.RECOVERY_REVISION_CONFLICT,
            stage_retained,
            self.folder,
            self.write_inventory(),
            profile(),
            reviews(),
            AS_OF,
            self.revision,
        )
        self.inventory["captures"].pop()
        self.write_inventory()
        sheet = self.folder / "pinned" / self.batch["resources"]["path"]
        target = self.folder / "other-file.csv"
        sheet.rename(target)
        sheet.symlink_to(target)
        self.assertReason(
            Reason.PATH_ESCAPE,
            stage_retained,
            self.folder,
            self.pin,
            profile(),
            reviews(),
            AS_OF,
            self.revision,
        )
