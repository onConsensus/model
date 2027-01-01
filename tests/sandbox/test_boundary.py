import io
import os
import tarfile
import unittest
import zipfile

from oc.core.errors import Reason
from oc.sandbox.archives import ArchiveLimits, read_archive
from oc.sandbox.boundary import Layout, list_tree, tree_digest
from oc_testing import Case, write_tree


class Layouts(Case):
    def test_directories_must_be_separate(self) -> None:
        root = self.tempdir().resolve()
        for name in ("source", "scratch", "artifacts", "state", "source/inner"):
            (root / name).mkdir()
        (root / "link").symlink_to(root / "source")
        good = {name: root / name for name in ("source", "scratch", "artifacts", "state")}
        Layout(**good)
        for change in (
            {"scratch": root / "source"},
            {"scratch": root / "source" / "inner"},
            {"source": root},
            {"scratch": root / "link"},
            {"artifacts": root / "absent"},
        ):
            with self.subTest(change=change):
                self.assertReason("SANDBOX_LAYOUT_INVALID", Layout, **(good | change))


class Trees(Case):
    def test_digest_sees_every_kind_of_change(self) -> None:
        root = self.tempdir()
        write_tree(root, {"a": b"1", "d/b": b"2", ".git/config": b"x"})
        (root / "l").symlink_to("a")
        original = tree_digest(root)
        self.assertEqual([e.path for e in list_tree(root)], ["a", "d/b", "l"])
        (root / ".git/config").write_bytes(b"y")
        self.assertEqual(tree_digest(root), original)
        seen = {original}
        (root / "a").chmod(0o755)
        seen.add(tree_digest(root))
        (root / "l").unlink()
        (root / "l").symlink_to("d/b")
        seen.add(tree_digest(root))
        (root / "d/b").rename(root / "d/c")
        seen.add(tree_digest(root))
        (root / "a").write_bytes(b"3")
        seen.add(tree_digest(root))
        self.assertEqual(len(seen), 5)

    def test_directory_link_is_not_followed(self) -> None:
        root, outside = self.tempdir(), self.tempdir()
        write_tree(outside, {"secret": b"x"})
        (root / "dir").symlink_to(outside)
        self.assertEqual([(e.path, e.kind) for e in list_tree(root)], [("dir", "link")])

    def test_special_file(self) -> None:
        root = self.tempdir()
        os.mkfifo(root / "fifo")
        self.assertReason(Reason.PATH_ESCAPE, tree_digest, root)


def make_zip(members: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return out.getvalue()


def make_tar(*members: tuple[tarfile.TarInfo, bytes]) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as archive:
        for info, data in members:
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return out.getvalue()


class Archives(Case):
    def test_reads_plain_archives(self) -> None:
        self.assertEqual(read_archive(make_zip({"a/b": b"1", "c": b""})), {"a/b": b"1", "c": b""})
        self.assertEqual(read_archive(make_tar((tarfile.TarInfo("a/b"), b"1"))), {"a/b": b"1"})

    def test_nested_by_content_or_name(self) -> None:
        inner = make_zip({"x": b"1"})
        tar = io.BytesIO()
        with tarfile.open(fileobj=tar, mode="w") as archive:
            archive.addfile(tarfile.TarInfo("x"))
        for name, data in (
            ("innocent.txt", inner),
            ("innocent.txt", make_tar((tarfile.TarInfo("x"), b"1"))),
            ("innocent.txt", tar.getvalue()),
            ("data.TGZ", b"not really"),
        ):
            with self.subTest(name=name):
                code = "SANDBOX_ARCHIVE_NESTED"
                self.assertReason(code, read_archive, make_zip({name: data}))
                self.assertReason(code, read_archive, make_tar((tarfile.TarInfo(name), data)))

    def test_escapes(self) -> None:
        for name in ("../x", "/etc/x", "a/../../x", "a\\..\\x"):
            with self.subTest(name=name):
                code = "SANDBOX_ARCHIVE_ESCAPE"
                self.assertReason(code, read_archive, make_zip({name: b""}))
                self.assertReason(code, read_archive, make_tar((tarfile.TarInfo(name), b"")))
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE, tarfile.CHRTYPE):
            info = tarfile.TarInfo("x")
            info.type, info.linkname = kind, "/etc/passwd"
            self.assertReason("SANDBOX_ARCHIVE_ESCAPE", read_archive, make_tar((info, b"")))
        link = zipfile.ZipInfo("x")
        link.external_attr = 0o120777 << 16
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as archive:
            archive.writestr(link, "/etc/passwd")
        self.assertReason("SANDBOX_ARCHIVE_ESCAPE", read_archive, out.getvalue())

    def test_limits(self) -> None:
        bomb = make_zip({"zeros": b"\0" * 5_000_000})
        self.assertLess(len(bomb), 10_000)
        for limits in (
            ArchiveLimits(max_member_bytes=1000),
            ArchiveLimits(max_total_bytes=1000),
            ArchiveLimits(max_members=0),
        ):
            self.assertReason("SANDBOX_ARCHIVE_LIMIT", read_archive, bomb, limits)
        two = make_zip({"a": b"x" * 600, "b": b"y" * 600})
        self.assertReason(
            "SANDBOX_ARCHIVE_LIMIT", read_archive, two, ArchiveLimits(max_total_bytes=1000)
        )

    def test_ambiguous_and_broken(self) -> None:
        good = make_zip({"a": b"x" * 100})
        for data in (make_zip({"A": b"1", "a": b"2"}), b"", b"junk", good[:60], good[:-30]):
            self.assertReason("SANDBOX_ARCHIVE_INVALID", read_archive, data)
        gz = make_tar((tarfile.TarInfo("a"), os.urandom(5000)))
        self.assertReason("SANDBOX_ARCHIVE_INVALID", read_archive, gz[:3000])


if __name__ == "__main__":
    unittest.main()

    def test_paths_have_a_flat_parser_budget(self) -> None:
        path = "/".join(["directory"] * 65 + ["report.txt"])
        self.assertReason("SANDBOX_ARCHIVE_LIMIT", read_archive, make_zip({path: b"invented"}))
