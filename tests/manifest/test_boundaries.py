"""Synthetic rights, ledger coverage and receipt binding regressions."""

from __future__ import annotations

from unittest.mock import patch

from manifest import archive
from manifest.test_manifest import ManifestCase
from oc.core.canonical import digest_bytes
from oc.manifest.records import DirectoryFiles
from oc.manifest.replay import replay_plan
from oc.manifest.runs import read_ledger, read_run


class ReplayBoundaries(ManifestCase):
    def test_an_undeclared_dataset_blocks_a_plan_with_an_equipped_machine(self) -> None:
        site = archive.Site()
        path = f"methodology/{archive.STUDY}/people.csv"
        site.extra_inputs = {path: b"synthetic,data\n"}
        manifest = self.build(site)
        self.assertEqual(manifest["verdict"], "UNKNOWN")
        self.assertIn(path, {item["path"] for item in manifest["inputs"]})
        plan = replay_plan(manifest, archive.environment())
        self.assertEqual(plan["status"], "BLOCKED")
        self.assertIn(
            ("permission", path, "UNKNOWN"),
            {(item["kind"], item["name"], item["state"]) for item in plan["prerequisites"]},
        )
        self.assertIn("MANIFEST_RIGHTS_UNKNOWN", {item["code"] for item in plan["findings"]})

    def test_a_missing_run_blocks_a_plan_even_with_all_inputs(self) -> None:
        plan = replay_plan(self.build(run=None), archive.environment())
        self.assertEqual(plan["status"], "BLOCKED")
        self.assertIn("MANIFEST_RUN_RECORD_MISSING", {item["code"] for item in plan["findings"]})

    def test_unlicensed_fallback_input_is_never_opened(self) -> None:
        original = DirectoryFiles.read

        def guarded(files: DirectoryFiles, path: str) -> bytes:
            self.assertNotEqual(path, archive.MODULE_ZIP)
            return original(files, path)

        with patch.object(DirectoryFiles, "read", guarded):
            result = self.build(denied=archive.MODULE_ZIP)
        self.assertEqual(result["verdict"], "FAIL")
        self.assertEqual(self.required(result), {"MANIFEST_RIGHTS_DENIED"})

    def test_recorded_runner_digest_is_required_in_the_local_environment(self) -> None:
        site = archive.Site()
        digest = digest_bytes(b"synthetic image")
        site.receipt_changes = {
            "runner_image": {"os": "synthetic", "sha256": digest.removeprefix("sha256:")}
        }
        manifest = self.build(site)
        self.assertEqual(manifest["toolchain"]["image"]["digest"], digest)
        environment = archive.environment()
        for observed, expected in (
            (None, "BLOCKED"),
            (digest, "READY"),
            (digest_bytes(b"other image"), "BLOCKED"),
        ):
            plan = replay_plan(
                manifest,
                environment
                if observed is None
                else environment
                | {
                    "runner_image_digest": observed,
                },
            )
            self.assertEqual(plan["status"], expected)


class RecordBoundaries(ManifestCase):
    def test_complete_lines_still_need_the_planned_case_count(self) -> None:
        rows = archive.ledger_rows()
        for selected in (rows[:3], [*rows, rows[0] | {"case_id": "extra-case"}]):
            report = self.build(ledger=archive.jsonl(selected))
            self.assertEqual((report["verdict"], report["run_state"]), ("FAIL", "partial"))
            self.assertIn("MANIFEST_LEDGER_INCOMPLETE", self.required(report))

    def test_ledger_rows_must_belong_to_the_receipt_attempt(self) -> None:
        for changed in ({"run_id": "123"}, {"attempt": 2}):
            ledger = archive.jsonl([row | changed for row in archive.ledger_rows()])
            report = self.build(ledger=ledger)
            self.assertEqual((report["verdict"], report["run_state"]), ("FAIL", "partial"))
            self.assertIn("MANIFEST_LEDGER_RUN_MISMATCH", self.required(report))
            self.assertEqual(report["seeds"]["distinct_in_ledger"], 0)

    def test_ledger_uses_strict_json(self) -> None:
        rows = archive.jsonl(archive.ledger_rows())
        for data in (
            rows.replace(b'"attempt": 1', b'"attempt": 1, "attempt": 2'),
            rows.replace(b'"completed"', b'"completed\xff"'),
        ):
            self.assertIn("MANIFEST_LEDGER_INVALID", read_ledger(data, "fixture").findings.codes)

    def test_malformed_runner_object_is_a_finding(self) -> None:
        site = archive.Site()
        site.receipt_changes = {"runner_image": "ubuntu"}
        report = self.build(site)
        self.assertEqual(report["verdict"], "FAIL")
        self.assertIn("MANIFEST_RECORD_INVALID", self.required(report))

    def test_run_attempt_slot_must_agree_with_the_record(self) -> None:
        raw = archive.run_record().replace(b'"run_attempt": 1', b'"run_attempt": 2')
        self.assertReason("MANIFEST_RECORD_INVALID", read_run, raw, "fixture")

    def test_directory_scan_refuses_link_in_prefix(self) -> None:
        root, elsewhere = self.tempdir(), self.tempdir()
        (elsewhere / "synthetic.json").write_text("{}")
        (root / "link").symlink_to(elsewhere, target_is_directory=True)
        self.assertReason("MANIFEST_NOT_REGULAR", DirectoryFiles(root).below, "link")
