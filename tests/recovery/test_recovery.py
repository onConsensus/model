import json
import unittest
from typing import Any

from oc.core.canonical import digest_bytes
from oc.core.errors import Reason
from oc.recovery.reasons import RecoveryReason as R
from oc.recovery.reconcile import dry_run, receipt, report_digest
from oc.recovery.register import discover
from oc.recovery.state import PrivateState
from oc.review.ledger import ReviewLedger
from oc_testing import FIXTURES, ROOT, Case, read_tree, run_cli
from recovery import exports
from recovery.exports import AS_OF, CLEAN, MIXED, evidence, export, profile, resource

Cells = list[dict[str, str]]


def reviews(document: dict[str, Any] | None = None) -> ReviewLedger:
    return ReviewLedger(exports.confirmation(document or profile()).document)


class Recovery(Case):
    def run_rows(self, resources: Cells, evidence_rows: Cells = [], **options: Any) -> Any:  # noqa: B006
        previous = options.pop("previous", ())
        batch, tables = export(resources, evidence_rows, **options)
        return dry_run(batch, tables, profile(), reviews(), AS_OF, previous)

    def assertRow(self, row: Any, disposition: str, *codes: R) -> None:
        found = (row["disposition"], set(row["reason_codes"]))
        self.assertEqual(found, (disposition, set(codes)), row["record_id"])


class Register(Recovery):
    def test_verified_export(self) -> None:
        report = self.run_rows(*CLEAN)
        self.assertEqual((report["status"], report["register_codes"]), ("DRY_RUN", []))
        self.assertEqual({row["disposition"] for row in report["rows"]}, {"candidate"})
        self.assertIsNone(report["accepted"])
        self.assertIsNone(report["last_readback"])

    def test_register_stays_pending_until_confirmed(self) -> None:
        batch, tables = export(*CLEAN)
        described = profile()
        renamed = described | {"register_version": "fixture-8"}
        for document, ledger, codes in (
            (None, None, {R.RECOVERY_PROFILE_MISSING}),
            (described, None, {R.RECOVERY_REGISTER_UNCONFIRMED}),
            # Confirming one description does not confirm another.
            (
                renamed,
                reviews(),
                {R.RECOVERY_REGISTER_UNCONFIRMED, R.RECOVERY_VERSION_MISMATCH},
            ),
        ):
            with self.subTest(codes=codes):
                report = dry_run(batch, tables, document, ledger, AS_OF)
                self.assertEqual(report["status"], "PENDING_REGISTER_LOOKUP")
                self.assertEqual(set(report["register_codes"]), codes)
                self.assertIsNone(report["accepted"])
        no_profile = dry_run(batch, tables, None, None, AS_OF)
        self.assertEqual(no_profile["resources"]["pending"], 3)
        self.assertEqual({row["record_id"] for row in no_profile["rows"]}, {""})

    def test_another_owner_version_or_register(self) -> None:
        for changes, code in (
            ({"custodian_ref": "someone-else"}, R.RECOVERY_CUSTODIAN_MISMATCH),
            ({"register_version": "fixture-6"}, R.RECOVERY_VERSION_MISMATCH),
            ({"register_id": "fixture-copy"}, R.RECOVERY_REGISTER_MISMATCH),
        ):
            with self.subTest(code=code):
                report = self.run_rows(*CLEAN, **changes)
                self.assertEqual(report["status"], "PENDING_REGISTER_LOOKUP")
                self.assertEqual(report["resources"]["candidate"], 0)
                for row in report["rows"]:
                    self.assertIn(code.value, row["reason_codes"])

    def test_another_project_is_rejected_whole(self) -> None:
        for changes, code in (
            ({"project": "another-project"}, R.RECOVERY_CROSS_PROJECT),
            ({"register_id": "fixture-other-register"}, R.RECOVERY_REGISTER_EXCLUDED),
        ):
            with self.subTest(code=code):
                report = self.run_rows(*CLEAN, **changes)
                self.assertEqual(report["status"], "REJECTED")
                for row in report["rows"]:
                    self.assertRow(row, "rejected", code)
                    self.assertEqual((row["record_id"], row["author"]), ("", ""))

    def test_missing_sheet_has_unknown_counts(self) -> None:
        batch, tables = export(*CLEAN, evidence=None)
        report = dry_run(batch, tables, profile(), reviews(), AS_OF)
        self.assertEqual(report["status"], "PENDING_REGISTER_LOOKUP")
        self.assertIsNone(report["evidence"])
        self.assertEqual(report["resources"]["candidate"], 0)
        self.assertIn(R.RECOVERY_SHEET_MISSING, report["register_codes"])

    def test_changed_headers_are_not_guessed(self) -> None:
        batch, tables = export(*CLEAN)
        moved = tables["resources"].replace(b"Fixture ID,Other names", b"Other names,Fixture ID")
        batch["resources"]["digest"] = digest_bytes(moved)
        report = dry_run(batch, tables | {"resources": moved}, profile(), reviews(), AS_OF)
        self.assertEqual(report["register_codes"], [R.RECOVERY_SCHEMA_MISMATCH.value])
        self.assertEqual(report["resources"]["pending"], 3)

    def test_widths_are_fixed(self) -> None:
        batch, tables = export(*CLEAN)
        for tab in ("resources", "evidence"):
            narrow = profile()
            narrow[tab]["columns"] = narrow[tab]["columns"][:-1]
            self.assertReason(Reason.SCHEMA_INVALID, dry_run, batch, tables, narrow, None, AS_OF)

    def test_changed_sheet_is_refused(self) -> None:
        batch, tables = export(*CLEAN)
        changed = tables | {"evidence": tables["evidence"] + b"\n"}
        self.assertReason(Reason.DIGEST_MISMATCH, dry_run, batch, changed, profile(), None, AS_OF)

    def test_discovery(self) -> None:
        good, _ = export(*CLEAN)
        copy, _ = export(*CLEAN, register_id="fixture-copy")
        newer, _ = export(*MIXED, **exports.newer())
        for batches, ledger, found, codes in (
            ([copy, good], reviews(), 1, ()),
            ([good, good], reviews(), 0, ()),
            ([good], None, None, (R.RECOVERY_REGISTER_UNCONFIRMED,)),
            ([copy], reviews(), None, (R.RECOVERY_REGISTER_MISMATCH,)),
            ([good, newer], reviews(), None, (R.RECOVERY_REGISTER_AMBIGUOUS,)),
        ):
            result = discover(profile(), batches, ledger, AS_OF)
            self.assertEqual((result.found, result.codes), (found, codes))
        nothing = discover(None, [good], reviews(), AS_OF)
        self.assertEqual(nothing.to_dict()["status"], "PENDING_REGISTER_LOOKUP")


class Rows(Recovery):
    def rows(self, *resources: dict[str, str], **options: Any) -> list[Any]:
        found: list[Any] = self.run_rows(list(resources), **options)["rows"]
        return found

    def test_original_values_are_preserved(self) -> None:
        row = self.run_rows(*CLEAN)["rows"][0]
        self.assertEqual(row["record_id"], "FIX-1")
        self.assertEqual(row["row"], 2)
        self.assertEqual(row["evidence_ids"], ["FIX-EV-1", "FIX-EV-2"])
        self.assertEqual(row["recorded_at"], "2025-11-01T09:00:00Z")
        self.assertEqual(self.run_rows(*CLEAN)["rows"][1]["aliases"], ["FIX-OLD-2", "FIX-LEGACY-2"])

    def test_faults_of_one_row(self) -> None:
        for cells, disposition, code in (
            ({"Fixture_ID": " "}, "pending", R.RECOVERY_ID_MISSING),
            ({"Programme": ""}, "pending", R.RECOVERY_PROJECT_UNSTATED),
            ({"Programme": "Other"}, "rejected", R.RECOVERY_CROSS_PROJECT),
            ({"Entered_by": ""}, "pending", R.RECOVERY_PROVENANCE_MISSING),
            ({"Entered_(UTC)": "1 Nov 2025"}, "pending", R.RECOVERY_TIME_INVALID),
            ({"Type": "idea"}, "pending", R.RECOVERY_KIND_UNKNOWN),
            ({"State": "DISPUTED"}, "pending", R.RECOVERY_DISPUTED),
            ({"Corrects": "FIX-404"}, "pending", R.RECOVERY_CORRECTION_BROKEN),
            ({"Corrects": "FIX-1"}, "pending", R.RECOVERY_CORRECTION_CYCLE),
            ({"Result": "see FIX-EV-9."}, "pending", R.RECOVERY_EVIDENCE_MISSING),
        ):
            with self.subTest(code=code):
                self.assertRow(self.rows(resource("FIX-1", **cells))[0], disposition, code)

    def test_malformed_row(self) -> None:
        batch, tables = export(*CLEAN)
        data = tables["resources"] + b"FIX-9,too,short\n"
        batch["resources"]["digest"] = digest_bytes(data)
        report = dry_run(batch, tables | {"resources": data}, profile(), reviews(), AS_OF)
        self.assertRow(report["rows"][3], "rejected", R.RECOVERY_ROW_MALFORMED)

    def test_same_identifier(self) -> None:
        one = resource("FIX-1")
        first, second = self.rows(one, one)
        self.assertRow(first, "candidate")
        self.assertRow(second, "duplicate", R.RECOVERY_ALREADY_KNOWN)
        for row in self.rows(one, one | {"Notes": "edited"}):
            self.assertRow(row, "pending", R.RECOVERY_ID_COLLISION)
        for row in self.rows(one, resource("fix_1 ")):
            self.assertRow(row, "pending", R.RECOVERY_ID_NEAR_MATCH)

    def test_aliases(self) -> None:
        same = {"Link": "https://example.invalid/a", "Statement": "One statement"}
        _, second = self.rows(
            resource("FIX-1", Other_names="FIX-OLD", **same), resource("FIX-OLD", **same)
        )
        self.assertRow(second, "duplicate", R.RECOVERY_ALREADY_KNOWN)
        self.assertEqual(second["related"], [{"relation": "DUPLICATE_OF", "record_id": "FIX-1"}])
        _, second = self.rows(
            resource("FIX-1", Other_names="FIX-OLD"), resource("FIX-2", Other_names="FIX-OLD")
        )
        self.assertRow(second, "pending", R.RECOVERY_ALIAS_CONFLICT)

    def test_same_url_is_not_the_same_source_or_claim(self) -> None:
        url = "https://example.invalid/paper"
        for cells, disposition, codes, relation in (
            ({"Revision": "r2"}, "candidate", (), "SAME_URL_OTHER_REVISION"),
            ({"SHA-256": "ab" * 32}, "candidate", (), "SAME_URL_OTHER_REVISION"),
            ({"Statement": "Another"}, "candidate", (), "SAME_SOURCE_OTHER_CLAIM"),
            ({}, "pending", (R.RECOVERY_POSSIBLE_DUPLICATE,), "POSSIBLE_DUPLICATE_OF"),
            ({"Revision": ""}, "pending", (R.RECOVERY_REVISION_UNKNOWN,), None),
        ):
            with self.subTest(relation=relation):
                first, second = self.rows(
                    resource("FIX-1", Link=url, Statement="One"),
                    resource("FIX-2", Link=url.replace("e", "E", 1), Statement="One")
                    | {"Link": "HTTPS://Example.invalid:443/paper#page=2"}
                    | cells,
                )
                self.assertRow(first, "candidate")
                self.assertRow(second, disposition, *codes)
                self.assertEqual(
                    [item["relation"] for item in second["related"]], [relation] if relation else []
                )

    def test_correction_chain_waits_for_its_target(self) -> None:
        rows = self.rows(
            resource("FIX-1", State="disputed"),
            resource("FIX-2", Corrects="FIX-1"),
            resource("FIX-3", Supersedes="FIX-2"),
            resource("FIX-4"),
        )
        self.assertRow(rows[1], "pending", R.RECOVERY_TARGET_PENDING)
        self.assertRow(rows[2], "pending", R.RECOVERY_TARGET_PENDING)
        self.assertRow(rows[3], "candidate")
        for row in self.rows(
            resource("FIX-1", Corrects="FIX-2"), resource("FIX-2", Supersedes="FIX-1")
        ):
            self.assertRow(row, "pending", R.RECOVERY_CORRECTION_CYCLE)

    def test_orphan_evidence(self) -> None:
        report = self.run_rows(
            [
                resource("FIX-1"),
                resource("FIX-2", State="disputed"),
                resource("FIX-3", Programme="X"),
            ],
            [
                evidence(f"FIX-EV-{n}", target)
                for n, target in enumerate(("FIX-1", "FIX-2", "FIX-3", ""))
            ],
        )
        rows = report["rows"][3:]
        self.assertRow(rows[0], "candidate")
        self.assertRow(rows[1], "pending", R.RECOVERY_TARGET_PENDING)
        self.assertRow(rows[2], "pending", R.RECOVERY_EVIDENCE_ORPHAN)
        self.assertRow(rows[3], "pending", R.RECOVERY_EVIDENCE_ORPHAN)


class Replay(Recovery):
    def test_second_import_proposes_nothing(self) -> None:
        first = self.run_rows(*MIXED)
        self.assertEqual(first, self.run_rows(*MIXED))
        second = self.run_rows(*MIXED, previous=[first])
        self.assertEqual(first["batch_key"], second["batch_key"])
        self.assertGreater(first["resources"]["candidate"], 0)
        for tab in ("resources", "evidence"):
            self.assertEqual(second[tab]["candidate"], 0)
            for name in ("received", "pending", "rejected"):
                self.assertEqual(first[tab][name], second[tab][name])

    def test_changed_bytes_after_an_import(self) -> None:
        first = self.run_rows([resource("FIX-1")])
        changed = self.run_rows(
            [resource("FIX-1", Notes="edited")], previous=[first], **exports.newer()
        )
        self.assertNotEqual(first["batch_key"], changed["batch_key"])
        self.assertRow(changed["rows"][0], "pending", R.RECOVERY_ID_COLLISION)
        # Links can point to records from the earlier import.
        later = self.run_rows(
            [resource("FIX-2", Corrects="FIX-1")], previous=[first], **exports.newer()
        )
        self.assertRow(later["rows"][0], "candidate")

    def test_batch_key(self) -> None:
        key = self.run_rows(*CLEAN)["batch_key"]
        exported_again = self.run_rows(*CLEAN, exported_at="2026-01-11T08:00:00Z")
        self.assertEqual(key, exported_again["batch_key"])
        batch, _ = export(*CLEAN)
        file = batch["file"] | {"revision": "fixture-revision-2"}
        self.assertNotEqual(key, self.run_rows(*CLEAN, file=file)["batch_key"])

    def test_receipt_names_no_record(self) -> None:
        report = self.run_rows(*MIXED)
        found = receipt(report)
        self.assertEqual(found["report_digest"], report_digest(report))
        counts = found["resources"]
        self.assertEqual(
            counts, {"received": 8, "candidate": 3, "duplicate": 1, "pending": 3, "rejected": 1}
        )
        for private in ("FIX-", "fixture", "synthetic", "example.invalid"):
            self.assertNotIn(private, json.dumps(found))


class State(Recovery):
    def test_state_is_private_complete_and_append_only(self) -> None:
        for unsafe in (ROOT, ROOT / "docs", ROOT / "docs" / "var"):
            self.assertReason(R.RECOVERY_STATE_UNSAFE, PrivateState, unsafe)
        directory = self.tempdir() / "state"
        state = PrivateState(directory)
        report = self.run_rows(*CLEAN)
        state.save(report)
        state.save(report)
        self.assertEqual(state.reports(), [report])
        (stored,) = directory.glob("*.json")
        self.assertEqual(stored.stat().st_mode & 0o777, 0o600)
        (directory / ".partial-crash").write_text("{")  # left by an interrupted run
        self.assertEqual(state.reports(), [report])
        stored.write_text(stored.read_text().replace("FIX-1", "FIX-7"))
        self.assertReason(R.RECOVERY_STATE_DAMAGED, state.reports)


class CommandLine(Case):
    def test_committed_fixtures(self) -> None:
        for name, files in exports.committed().items():
            self.assertEqual(read_tree(FIXTURES / "recovery" / name), files)

    def test_recover_and_register(self) -> None:
        root = FIXTURES / "recovery" / "mixed"
        profile_path = ("--profile", str(root / "profile.json"))
        confirmed = (*profile_path, "--reviews", str(root / "reviews.json"))
        base = ("recover", str(root), "--as-of", AS_OF)
        self.assertEqual(run_cli(*base)[0], 4)
        self.assertEqual(run_cli(*base, *profile_path)[1]["status"], "PENDING_REGISTER_LOOKUP")
        state = ("--state", str(self.tempdir() / "state"))
        code, first = run_cli(*base, *confirmed, *state)
        self.assertEqual((code, first["resources"]["candidate"]), (0, 3))
        code, second = run_cli(*base, *confirmed, *state)
        self.assertEqual((code, second["resources"]["candidate"]), (0, 0))
        find = ("register", str(root / "batch.json"), "--as-of", AS_OF)
        self.assertEqual(run_cli(*find)[0], 4)
        self.assertEqual(run_cli(*find, *confirmed), (0, run_cli(*find, *confirmed)[1]))


if __name__ == "__main__":
    unittest.main()
