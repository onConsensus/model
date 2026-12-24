"""Reproducibility manifests: identity, gaps, run states and rights."""

from __future__ import annotations

import json
from typing import Any

import oc_testing
from manifest import archive
from oc.core.canonical import pretty
from oc.core.offline import SnapshotPolicy
from oc.manifest.catalog import RecordKind, build_catalog, classify, latest_package
from oc.manifest.manifest import (
    RightsContext,
    build_manifest,
    differences,
    store_manifest,
    verify_manifest,
)
from oc.manifest.package import read_package
from oc.manifest.records import DirectoryFiles
from oc.manifest.runs import read_ledger, read_run

AS_OF = "2026-02-01T00:00:00Z"


class ManifestCase(oc_testing.Case):
    def build(
        self,
        site: archive.Site | None = None,
        *,
        changes: dict[str, bytes | None] | None = None,
        run: bytes | None = archive.run_record(),
        ledger: bytes | None = None,
        denied: str | None = None,
        rights: bool = True,
    ) -> dict[str, Any]:
        site = site or archive.Site()
        files = site.files()
        for path, data in (changes or {}).items():
            if data is None:
                del files[path]
            else:
                files[path] = data
        self.root = self.tempdir()
        oc_testing.write_tree(self.root, files)
        source = DirectoryFiles(self.root)
        policy = SnapshotPolicy(archive.policy(denied))
        return build_manifest(
            source,
            read_package(source, site.package),
            archive.STUDY,
            run=read_run(run, "run") if run is not None else None,
            ledger=read_ledger(ledger, "ledger") if ledger is not None else None,
            rights=RightsContext(policy, policy.revision, AS_OF) if rights else None,
        )

    def required(self, manifest: dict[str, Any]) -> set[str]:
        return {i["code"] for i in manifest["findings"] if i["required"] and i["code"]}


class ManifestTest(ManifestCase):
    def test_complete_manifest(self) -> None:
        ledger = archive.jsonl(archive.ledger_rows())
        manifest = self.build(ledger=ledger)
        self.assertEqual(manifest["verdict"], "PASS")
        self.assertEqual(manifest["run_state"], "completed")
        self.assertEqual(manifest["evidence_class"], "confirmatory")
        self.assertEqual(manifest["seeds"]["seed_commit"], archive.REGISTERED)
        self.assertEqual(manifest["seeds"]["distinct_in_ledger"], 8)
        self.assertEqual(
            manifest["toolchain"]["modules"],
            [{"path": "example.invalid/dice", "version": "v1.0.0", "sum": "h1:synthetic="}],
        )
        self.assertIs(manifest["establishes_reproduction"], False)
        self.assertEqual(manifest, self.build(ledger=ledger), "a replay must be identical")
        # The image has no digest and one licence is unconfirmed: visible, not fatal.
        self.assertEqual(
            {i["code"] for i in manifest["findings"] if i["code"]},
            {"MANIFEST_IMAGE_UNPINNED", "MANIFEST_LICENCE_UNCONFIRMED"},
        )

    def test_same_output_from_different_inputs(self) -> None:
        other = archive.Site()
        other.source = "c" * 40
        other.extra_inputs = {"scripts/helper.py": b"# another input\n"}
        run = archive.run_record(archive.attempt() | {"head_sha": other.source})
        left, right = self.build(), self.build(other, run=run)
        self.assertEqual(left["observation"], right["observation"])
        self.assertNotEqual(left["manifest_digest"], right["manifest_digest"])
        self.assertEqual(differences(left, right), ["execution", "implementation", "package"])
        catalog = build_catalog(DirectoryFiles(self.merge(other)))
        self.assertEqual(len(catalog["results"]), 1)
        self.assertEqual(len(catalog["results"][0]["packages"]), 2)

    def merge(self, other: archive.Site) -> Any:
        root = self.tempdir()
        oc_testing.write_tree(root, archive.Site().files() | other.package_files())
        return root

    def test_missing_toolchain(self) -> None:
        site = archive.Site()
        site.runtimes = {}
        manifest = self.build(site)
        self.assertEqual(manifest["verdict"], "UNKNOWN")
        self.assertEqual(self.required(manifest), {"MANIFEST_TOOLCHAIN_MISSING"})
        site.runtimes = {"python": "3.12.1", "go": "go1.27.4"}
        self.assertEqual(self.required(self.build(site)), {"MANIFEST_TOOLCHAIN_MISMATCH"})

    def test_run_states_are_preserved(self) -> None:
        failed_first = archive.run_record(archive.attempt(1, "failure"), archive.attempt(2))
        for run, state, codes in (
            (archive.run_record(), "completed", set()),
            (failed_first, "failed", {"MANIFEST_RUN_UNSUCCESSFUL"}),
            (
                archive.run_record(archive.attempt(1, "cancelled")),
                "partial",
                {"MANIFEST_RUN_UNSUCCESSFUL"},
            ),
            (None, "unknown", {"MANIFEST_RUN_RECORD_MISSING"}),
        ):
            with self.subTest(state):
                manifest = self.build(run=run)
                self.assertEqual(manifest["run_state"], state)
                self.assertEqual(self.required(manifest), codes)

    def test_later_success_does_not_hide_an_earlier_failure(self) -> None:
        site = archive.Site()
        site.receipt_changes = {"attempt": "2"}
        run = archive.run_record(archive.attempt(1, "failure"), archive.attempt(2))
        manifest = self.build(site, run=run)
        self.assertEqual(manifest["run_state"], "completed")
        self.assertEqual(
            [a["conclusion"] for a in manifest["execution"]["attempts"]], ["failure", "success"]
        )

    def test_a_successful_run_with_failed_cases_is_partial(self) -> None:
        rows = archive.ledger_rows()
        rows[0] |= {"status": "failed", "output_sha256": None, "failure": {"kind": "exit"}}
        for ledger in (archive.jsonl(rows), archive.jsonl(archive.ledger_rows())[:-30]):
            self.assertEqual(self.build(ledger=ledger)["run_state"], "partial")
        rows[0] |= {"status": "missing", "failure": None}
        self.assertEqual(self.build(ledger=archive.jsonl(rows))["run_state"], "partial")

    def test_ambiguous_attempt(self) -> None:
        site = archive.Site()
        for value in (None, "2", "1.0"):
            site.receipt_changes = {"attempt": value}
            with self.subTest(value):
                self.assertIn("MANIFEST_ATTEMPT_AMBIGUOUS", self.required(self.build(site)))
        gap = json.loads(archive.run_record())
        gap["attempts"] = {"2": archive.attempt(2)}
        self.assertReason("MANIFEST_ATTEMPT_AMBIGUOUS", read_run, archive.pretty(gap), "run")

    def test_record_of_another_run(self) -> None:
        elsewhere = archive.run_record(archive.attempt() | {"head_sha": "d" * 40})
        self.assertEqual(self.required(self.build(run=elsewhere)), {"MANIFEST_RUN_MISMATCH"})
        other_run = archive.Site()
        other_run.run_id = "9000000002"
        self.assertEqual(self.required(self.build(other_run)), {"MANIFEST_RUN_MISMATCH"})
        foreign = archive.attempt() | {"id": 7}
        self.assertReason("MANIFEST_RECORD_INVALID", read_run, archive.run_record(foreign), "run")

    def test_failed_control(self) -> None:
        site = archive.Site()
        site.result["checks"]["biased_coin_is_detected"] = False
        manifest = self.build(site)
        self.assertEqual(manifest["run_state"], "failed")
        self.assertEqual(self.required(manifest), {"MANIFEST_CONTROL_FAILED"})
        self.assertEqual(
            manifest["observation"]["controls"],
            {"every_toss_counted": True, "biased_coin_is_detected": False},
        )
        site.result["checks"] = {}
        self.assertEqual(self.required(self.build(site)), {"MANIFEST_CONTROLS_MISSING"})

    def test_unregistered_study_stays_unknown(self) -> None:
        site = archive.Site()
        files = site.study_files()
        path = f"methodology/{archive.STUDY}/protocol/v1.json"
        del files[path]
        site.study_files = lambda: files  # type: ignore[method-assign]
        manifest = self.build(site)
        self.assertEqual(manifest["evidence_class"], "unregistered")
        self.assertEqual(manifest["verdict"], "UNKNOWN")
        self.assertEqual(
            self.required(manifest), {"MANIFEST_PROTOCOL_MISSING", "MANIFEST_RIGHTS_UNKNOWN"}
        )

    def test_protocol_edited_after_the_run(self) -> None:
        path = f"methodology/{archive.STUDY}/protocol/v1.json"
        changed = archive.protocol() | {"class": "exploratory"}
        manifest = self.build(changes={path: archive.pretty(changed)})
        self.assertEqual(self.required(manifest), {"MANIFEST_PROTOCOL_CHANGED"})
        self.assertEqual(manifest["evidence_class"], "confirmatory", "the package decides")

        gone = self.build(changes={path: None})
        self.assertEqual(self.required(gone), {"MANIFEST_PROTOCOL_CHANGED"})

    def test_protocol_that_names_something_else(self) -> None:
        for change in ({"study": "experiment-other"}, {"version": 2}):
            site = archive.Site()
            site.protocol |= change
            with self.subTest(change):
                self.assertIn("MANIFEST_RECORD_INVALID", self.required(self.build(site)))

    def test_passed_checks_are_listed(self) -> None:
        passed = {i["check"] for i in self.build()["findings"] if i["outcome"] == "PASS"}
        self.assertLessEqual({"protocol", "toolchain", "controls", "input-rights"}, passed)

    def test_inputs_and_rights(self) -> None:
        manifest = self.build(rights=False)
        self.assertEqual(self.required(manifest), {"MANIFEST_RIGHTS_UNKNOWN"})
        self.assertEqual({i["permission"] for i in manifest["inputs"]}, {"UNKNOWN"})
        manifest = self.build(denied=archive.MODULE_ZIP)
        self.assertEqual(self.required(manifest), {"MANIFEST_RIGHTS_DENIED"})
        manifest = self.build(changes={archive.MODULE_ZIP: None})
        self.assertEqual(self.required(manifest), {"MANIFEST_INPUT_MISSING"})
        manifest = self.build(changes={archive.MODULE_ZIP: b"other bytes"})
        self.assertEqual(self.required(manifest), {"MANIFEST_INPUT_CHANGED"})

    def test_only_the_studys_own_files_are_its_implementation(self) -> None:
        site = archive.Site()
        site.extra_inputs = {
            "methodology/experiment-other/run.py": b"# another study\n",
            "methodology/experiment-other/go.sum": b"another lockfile\n",
        }
        manifest, folder = self.build(site), f"methodology/{archive.STUDY}"
        self.assertEqual(
            [i["path"] for i in manifest["implementation"]["scripts"]],
            [f"{folder}/experiment.py", f"{folder}/go.mod", f"{folder}/go.sum"],
        )
        self.assertEqual(
            [i["path"] for i in manifest["toolchain"]["lockfiles"]],
            [f"{folder}/go.mod", f"{folder}/go.sum"],
        )

    def test_modules_without_a_lockfile(self) -> None:
        site = archive.Site()
        files = site.study_files()
        del files[f"methodology/{archive.STUDY}/go.sum"]
        site.study_files = lambda: files  # type: ignore[method-assign]
        self.assertEqual(self.required(self.build(site)), {"MANIFEST_TOOLCHAIN_MISSING"})

    def test_article_must_be_in_the_package(self) -> None:
        site = archive.Site()
        files = site.study_files()
        del files[f"_drafts/{archive.STUDY}.md"]
        site.study_files = lambda: files  # type: ignore[method-assign]
        self.assertEqual(self.required(self.build(site)), {"MANIFEST_ARTICLE_MISSING"})

    def test_undeclared_dataset_has_unknown_rights(self) -> None:
        site = archive.Site()
        site.extra_inputs = {f"methodology/{archive.STUDY}/other.csv": b"x\n"}
        self.assertEqual(self.required(self.build(site)), {"MANIFEST_RIGHTS_UNKNOWN"})

    def test_sampled_study_needs_its_seed(self) -> None:
        site = archive.Site()
        site.protocol["inclusion"] |= {"kind": "sample"}
        self.assertEqual(self.build(site)["verdict"], "PASS")
        del site.result["seed_commit"]
        self.assertEqual(self.required(self.build(site)), {"MANIFEST_SEED_MISSING"})

    def test_unknown_study(self) -> None:
        self.build()
        source = DirectoryFiles(self.root)
        package = read_package(source, archive.PACKAGE)
        self.assertReason("MANIFEST_STUDY_UNKNOWN", build_manifest, source, package, "other")

    def test_stored_manifest_is_immutable(self) -> None:
        manifest, folder = self.build(), self.tempdir()
        path = store_manifest(folder, manifest)
        self.assertEqual(store_manifest(folder, manifest), path)
        self.assertEqual(verify_manifest(json.loads(path.read_bytes())), manifest)
        path.write_text(pretty(manifest | {"run_state": "failed"}))
        self.assertReason("DIGEST_MISMATCH", verify_manifest, json.loads(path.read_bytes()))
        self.assertReason("MANIFEST_EXISTS", store_manifest, folder, manifest)
        for forged in ({"establishes_reproduction": True}, {"verdict": "GOOD"}):
            self.assertReason("SCHEMA_INVALID", verify_manifest, manifest | forged)


class LedgerTest(oc_testing.Case):
    def codes(self, data: bytes) -> tuple[str, ...]:
        return read_ledger(data, "ledger").findings.codes

    def test_failed_and_censored_cases_are_counted(self) -> None:
        rows = archive.ledger_rows()
        rows[0]["status"] = "censored"
        rows[1] |= {
            "status": "failed",
            "output_sha256": None,
            "failure": {"kind": "exit", "exit_code": 1, "detail": "synthetic"},
        }
        ledger = read_ledger(archive.jsonl(rows), "ledger")
        self.assertEqual(
            ledger.to_dict(),
            {
                "rows": 8,
                "completed": 6,
                "censored": 1,
                "failed": 1,
                "missing": 0,
                "duplicates": [],
                "interrupted": False,
            },
        )

    def test_interrupted_ledger(self) -> None:
        data = archive.jsonl(archive.ledger_rows())
        for cut in (data[:-30], data[:-1]):
            self.assertEqual(self.codes(cut), ("MANIFEST_LEDGER_INTERRUPTED",))
        self.assertIn("MANIFEST_LEDGER_INTERRUPTED", self.codes(b""))

    def test_bad_row_before_an_interruption_is_still_reported(self) -> None:
        data = b"not json\n" + archive.jsonl(archive.ledger_rows())[:-30]
        self.assertEqual(
            self.codes(data), ("MANIFEST_LEDGER_INTERRUPTED", "MANIFEST_LEDGER_INVALID")
        )

    def test_invalid_rows(self) -> None:
        rows = archive.ledger_rows()
        self.assertEqual(self.codes(archive.jsonl([*rows, rows[0]])), ("MANIFEST_LEDGER_INVALID",))
        rows[0]["output_sha256"] = None  # completed without an output
        self.assertEqual(self.codes(archive.jsonl(rows)), ("MANIFEST_LEDGER_INVALID",))
        failure = {"kind": "exit"}
        for state, output, reason in (
            ("completed", "0" * 64, failure),
            ("failed", "0" * 64, failure),
            ("failed", None, None),
            ("missing", "0" * 64, None),
            ("missing", None, failure),
            ("skipped", None, None),
        ):
            rows = archive.ledger_rows()
            rows[0] |= {"status": state, "output_sha256": output, "failure": reason}
            with self.subTest(state=state, output=output, reason=reason):
                self.assertIn("MANIFEST_LEDGER_INVALID", self.codes(archive.jsonl(rows)))
        rows = archive.ledger_rows()
        rows[3] |= {"status": "missing", "output_sha256": None}
        self.assertEqual(self.codes(archive.jsonl(rows)), ("MANIFEST_LEDGER_INCOMPLETE",))


class CatalogTest(oc_testing.Case):
    def test_record_kinds_stay_apart(self) -> None:
        study, package = f"methodology/{archive.STUDY}", archive.PACKAGE
        for path, kind in (
            (f"{study}/protocol/v1.json", RecordKind.PROTOCOL),
            (f"{study}/experiment.py", RecordKind.IMPLEMENTATION),
            (f"{study}/tosses.csv", RecordKind.INPUT),
            (f"{study}/result.json", RecordKind.OBSERVATION),
            (f"{package}/receipt.json", RecordKind.OBSERVATION),
            (f"{package}/inputs/{study}/protocol/v1.json", RecordKind.INPUT),
            (archive.RECORD, RecordKind.OBSERVATION),
            (f"methodology/editions/{archive.STUDY}/v1.0/edition.json", RecordKind.RELEASE),
            ("_data/publication_editions.json", RecordKind.RELEASE),
            ("README.md", RecordKind.OTHER),
        ):
            self.assertIs(classify(path), kind, path)

    def test_latest_package(self) -> None:
        root = self.tempdir()
        oc_testing.write_tree(root, archive.Site().files())
        files = DirectoryFiles(root)
        latest = latest_package(files, archive.STUDY)
        assert latest is not None
        self.assertEqual(latest["package"], archive.PACKAGE)
        self.assertIsNone(latest_package(files, "other"))
