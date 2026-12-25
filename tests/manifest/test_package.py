"""Package verification: inventory, paths, sizes, digests and receipt."""

from __future__ import annotations

import json
from typing import Any

import oc_testing
from manifest import archive
from oc.core.contracts import Outcome
from oc.core.interfaces import IndexedFile
from oc.manifest.package import Package, read_package
from oc.manifest.records import DirectoryFiles, IndexFiles, exact, parse_record

PACKAGE = archive.PACKAGE


class PackageTest(oc_testing.Case):
    def check(self, files: dict[str, bytes]) -> Package:
        self.root = self.tempdir()
        oc_testing.write_tree(self.root, files)
        return read_package(DirectoryFiles(self.root), PACKAGE)

    def codes(self, files: dict[str, bytes]) -> set[str]:
        package = self.check(files)
        self.assertIs(package.findings.verdict, Outcome.FAIL)
        return set(package.findings.codes)

    def edited(self, name: str, change: Any) -> dict[str, bytes]:
        """The archive with one JSON record changed and the inventory kept honest."""
        files = archive.Site().files()
        path = f"{PACKAGE}/{name}"
        document = json.loads(files[path])
        change(document)
        files[path] = archive.pretty(document)
        if name != "manifest.json":
            manifest = json.loads(files[f"{PACKAGE}/manifest.json"])
            manifest["files"][name] = {
                "bytes": len(files[path]),
                "sha256": archive.sha(files[path]),
            }
            files[f"{PACKAGE}/manifest.json"] = archive.pretty(manifest)
        return files

    def test_valid_package_passes(self) -> None:
        package = self.check(archive.Site().files())
        self.assertIs(package.findings.verdict, Outcome.PASS)
        self.assertEqual(package.studies, (archive.STUDY,))
        self.assertEqual(package.source_commit, archive.SOURCE)

    def test_same_view_through_a_repository_index(self) -> None:
        tree = archive.Site().files()

        class Index:
            revision = f"git:{archive.SOURCE}"

            def files(self) -> list[IndexedFile]:
                return [IndexedFile(path, "", "file") for path in tree]

            def edges(self) -> list[Any]:
                return []

            def read(self, path: str) -> bytes:
                return tree[path]

        through_index = read_package(IndexFiles(Index()), PACKAGE)
        self.assertEqual(through_index, self.check(tree))

    def test_changed_bytes(self) -> None:
        files = archive.Site().files()
        path = f"{PACKAGE}/results/{archive.STUDY}.json"
        files[path] = files[path].replace(b"5", b"6")
        self.assertEqual(
            self.codes(files), {"MANIFEST_DIGEST_MISMATCH", "MANIFEST_RESULT_MISMATCH"}
        )
        files[path] += b"\n"
        self.assertIn("MANIFEST_SIZE_MISMATCH", self.codes(files))

    def test_missing_and_unlisted_files(self) -> None:
        files = archive.Site().files()
        del files[f"{PACKAGE}/inputs/scripts/run_experiments.py"]
        self.assertEqual(self.codes(files), {"MANIFEST_FILE_MISSING", "MANIFEST_INPUT_MISSING"})
        files = archive.Site().files() | {f"{PACKAGE}/results/other.json": b"{}"}
        self.assertEqual(self.codes(files), {"MANIFEST_FILE_UNLISTED", "MANIFEST_RESULT_UNLISTED"})

    def test_paths_that_escape_or_collide(self) -> None:
        for name in ("../outside", "/etc/hosts", "inputs/./x", "inputs\\x", "inputs//x"):
            with self.subTest(name):

                def add(document: Any, name: str = name) -> None:
                    document["files"][name] = {"bytes": 0, "sha256": "0" * 64}

                self.assertEqual(
                    self.codes(self.edited("manifest.json", add)), {"MANIFEST_PATH_UNSAFE"}
                )

        def collide(document: Any) -> None:
            document["files"]["RECEIPT.json"] = document["files"]["receipt.json"]

        self.assertIn("MANIFEST_PATH_AMBIGUOUS", self.codes(self.edited("manifest.json", collide)))

    def test_malformed_inventory(self) -> None:
        for size in (-1, True, "3", None):

            def resize(document: Any, size: Any = size) -> None:
                document["files"]["receipt.json"]["bytes"] = size

            with self.subTest(size):
                self.assertIn(
                    "MANIFEST_RECORD_INVALID", self.codes(self.edited("manifest.json", resize))
                )
        for listed in ({}, [], None):

            def replace(document: Any, listed: Any = listed) -> None:
                document["files"] = listed

            with self.subTest(listed):
                self.assertIn(
                    "MANIFEST_RECORD_INVALID", self.codes(self.edited("manifest.json", replace))
                )

    def test_links_are_refused(self) -> None:
        self.check(archive.Site().files())
        target = self.root / PACKAGE / "receipt.json"
        target.replace(self.root / "elsewhere.json")
        target.symlink_to(self.root / "elsewhere.json")
        package = read_package(DirectoryFiles(self.root), PACKAGE)
        self.assertIn("MANIFEST_NOT_REGULAR", package.findings.codes)
        self.assertIs(package.findings.verdict, Outcome.FAIL)

    def test_receipt_must_agree_with_the_package(self) -> None:
        def source(document: Any) -> None:
            document["source_commit"] = "c" * 40

        def modified(document: Any) -> None:
            document["source_modified"] = True

        def silent(document: Any) -> None:
            del document["source_modified"]

        def inputs(document: Any) -> None:
            document["inputs"]["scripts/run_experiments.py"] = "0" * 64

        def no_inputs(document: Any) -> None:
            document["inputs"] = {}

        def script(document: Any) -> None:
            document["results"][0]["script_sha256"] = "0" * 64

        def twice(document: Any) -> None:
            document["results"].append(document["results"][0])

        for change, code in (
            (source, "MANIFEST_SOURCE_MISMATCH"),
            (modified, "MANIFEST_SOURCE_MODIFIED"),
            (silent, "MANIFEST_SOURCE_MODIFIED"),
            (inputs, "MANIFEST_INPUT_CHANGED"),
            (script, "MANIFEST_SCRIPT_MISMATCH"),
            (twice, "MANIFEST_RECORD_INVALID"),
        ):
            with self.subTest(change.__name__):
                self.assertEqual(self.codes(self.edited("receipt.json", change)), {code})

        self.assertEqual(
            self.codes(self.edited("receipt.json", no_inputs)),
            {"MANIFEST_RECORD_INVALID", "MANIFEST_INPUT_CHANGED"},
        )

    def test_unreadable_records(self) -> None:
        for data in (b"", b"[]", b'{"a": NaN}', b'{"a": 1, "a": 2}', b"\xff"):
            files = archive.Site().files() | {f"{PACKAGE}/receipt.json": data}
            with self.subTest(data):
                self.assertIn("MANIFEST_RECORD_INVALID", self.codes(files))

    def test_missing_package(self) -> None:
        root = DirectoryFiles(self.tempdir())
        self.assertReason("SOURCE_MISSING", read_package, root, PACKAGE)
        self.assertReason("PATH_ESCAPE", read_package, root, "../elsewhere")


class RecordTest(oc_testing.Case):
    def test_numbers_keep_every_digit(self) -> None:
        text = b'{"a": 0.10000000000000000555, "b": 18446744073709551615, "c": 1e-7, "d": 3}'
        self.assertEqual(
            exact(parse_record(text, "x")),
            {
                "a": "0.10000000000000000555",
                "b": "18446744073709551615",
                "c": "0.0000001",
                "d": 3,
            },
        )
