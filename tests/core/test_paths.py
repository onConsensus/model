import os
import unittest

from oc.core.canonical import digest_bytes
from oc.core.errors import Reason
from oc.core.paths import line_span, read_below, read_verified, safe_relpath
from oc_testing import Case


class Paths(Case):
    def test_escapes(self) -> None:
        bad = ("", "/etc/passwd", "..", "../x", "a/../../x", "a/./b", "a//b", "a/", "a\\b", "a\0b")
        for text in bad:
            with self.subTest(text=text):
                self.assertReason(Reason.PATH_ESCAPE, safe_relpath, text)

    def test_links_and_special_files_are_refused(self) -> None:
        root, outside = self.tempdir(), self.tempdir()
        (outside / "secret").write_bytes(b"secret")
        (root / "real").mkdir()
        (root / "real" / "file").write_bytes(b"ok")
        (root / "link").symlink_to(outside / "secret")
        (root / "dirlink").symlink_to(outside)
        (root / "inside").symlink_to(root / "real")
        os.mkfifo(root / "fifo")
        self.assertEqual(read_below(root, "real/file"), b"ok")
        for path in ("link", "dirlink/secret", "inside/file", "fifo"):
            with self.subTest(path=path):
                self.assertReason(Reason.PATH_ESCAPE, read_below, root, path)
        self.assertReason(Reason.SOURCE_MISSING, read_below, root, "absent")
        self.assertReason(Reason.SOURCE_MISSING, read_below, root, "real/file/x")

    def test_limit_and_digest(self) -> None:
        root = self.tempdir()
        (root / "f").write_bytes(b"12345")
        self.assertEqual(read_below(root, "f", limit=5), b"12345")
        self.assertReason(Reason.SOURCE_TOO_LARGE, read_below, root, "f", limit=4)
        self.assertEqual(read_verified(root, "f", digest_bytes(b"12345")), b"12345")
        self.assertReason(Reason.DIGEST_MISMATCH, read_verified, root, "f", digest_bytes(b""))

    def test_line_span(self) -> None:
        self.assertEqual(line_span(b"a\nb\r\nc", 2, 3), b"b\r\nc")
        self.assertEqual(line_span(b"a\n", 1, 1), b"a")
        for start, end in ((0, 1), (2, 1), (1, 2)):
            self.assertReason(Reason.LOCATOR_INVALID, line_span, b"a\n", start, end)


if __name__ == "__main__":
    unittest.main()
