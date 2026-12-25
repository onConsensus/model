"""Shared test support. Importing it makes `src/` importable from a clean checkout."""

from __future__ import annotations

import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "synthetic"
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))


def _offline(event: str, args: tuple[Any, ...]) -> None:
    """Fail any test that would leave this machine."""
    if event == "socket.getaddrinfo":
        host = args[0]
    elif event == "socket.connect" and isinstance(args[1], tuple):
        host = args[1][0]
    else:
        return
    if host not in ("127.0.0.1", "::1", "localhost", None):
        raise RuntimeError("tests must run offline")


sys.addaudithook(_offline)

from oc.core.cli import main  # noqa: E402
from oc.core.errors import OcError  # noqa: E402


def run_cli(*argv: str) -> tuple[int, Any]:
    """Run `oc` in this process and return (exit code, parsed output)."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = main(list(argv))
    return code, json.loads(out.getvalue())


class Case(unittest.TestCase):
    def assertReason(self, code: str, call: Callable[..., Any], *args: Any, **kw: Any) -> OcError:
        """`call` must raise OcError with exactly this reason code."""
        with self.assertRaises(OcError) as caught:
            call(*args, **kw)
        self.assertEqual(str(caught.exception.code), str(code))
        return caught.exception

    def tempdir(self) -> Path:
        path = Path(tempfile.mkdtemp(prefix="oc-test-"))
        self.addCleanup(shutil.rmtree, path, ignore_errors=True)
        return path


def write_tree(root: Path, files: dict[str, bytes]) -> None:
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def read_tree(root: Path) -> dict[str, bytes]:
    return dict(_walk(root))


def _walk(root: Path) -> Iterator[tuple[str, bytes]]:
    for path in sorted(root.rglob("*")):
        if path.is_file():
            yield path.relative_to(root).as_posix(), path.read_bytes()
