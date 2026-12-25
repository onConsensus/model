"""Reading recorded evidence without changing it.

Website records are not oc contracts: their digests are bare hex, they contain
decimals, and some integers exceed what canonical JSON allows. This module
parses them strictly and converts values exactly, so no digit is lost.
"""

from __future__ import annotations

import json
import os
import re
import stat
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any, NoReturn, Protocol

from oc.core.canonical import MAX_SAFE_INTEGER
from oc.core.errors import OcError
from oc.core.interfaces import RepositoryIndex
from oc.core.paths import read_below, safe_relpath
from oc.manifest.reasons import ManifestReason as R

HEX64 = re.compile(r"[0-9a-f]{64}")
HEX40 = re.compile(r"[0-9a-f]{40}")
STUDY = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


class EvidenceFiles(Protocol):
    """Files at one revision. `below` lists every file under a directory."""

    def below(self, prefix: str) -> Sequence[str]: ...

    def read(self, path: str) -> bytes: ...


class DirectoryFiles:
    """A directory on disk. A link or special file is refused, never followed."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def below(self, prefix: str) -> Sequence[str]:
        found: list[str] = []
        pending = [safe_relpath(prefix).as_posix()]
        while pending:
            folder = pending.pop()
            try:
                entries = sorted(os.scandir(self._root / folder), key=lambda entry: entry.name)
            except (FileNotFoundError, NotADirectoryError):
                continue
            for entry in entries:
                path = f"{folder}/{entry.name}"
                mode = entry.stat(follow_symlinks=False).st_mode
                if stat.S_ISDIR(mode):
                    pending.append(path)
                elif stat.S_ISREG(mode):
                    found.append(path)
                else:
                    raise OcError(R.MANIFEST_NOT_REGULAR, "a link or special file", where=path)
        return sorted(found)

    def read(self, path: str) -> bytes:
        return read_below(self._root, path)


class IndexFiles:
    """The same view over a RepositoryIndex, which describes one exact commit."""

    def __init__(self, index: RepositoryIndex) -> None:
        self._index = index
        self._paths = sorted(file.path for file in index.files())

    def below(self, prefix: str) -> Sequence[str]:
        return [path for path in self._paths if path.startswith(prefix.rstrip("/") + "/")]

    def read(self, path: str) -> bytes:
        return self._index.read(path)


def exists(files: EvidenceFiles, path: str) -> bool:
    try:
        files.read(path)
    except OcError:
        return False
    return True


def _refuse_constant(_: str) -> NoReturn:
    raise ValueError("not JSON")


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("an object repeats a key")
    return result


def parse_record(data: bytes, where: str) -> Any:
    """Parse a recorded JSON document. Decimals stay exact; repeated keys are refused."""
    try:
        return json.loads(
            data.decode("utf-8"),
            parse_float=Decimal,
            parse_constant=_refuse_constant,
            object_pairs_hook=_unique,
        )
    except (ValueError, RecursionError):
        raise OcError(R.MANIFEST_RECORD_INVALID, "not strict UTF-8 JSON", where=where) from None


def parse_object(data: bytes, where: str) -> dict[str, Any]:
    value = parse_record(data, where)
    if not isinstance(value, dict):
        raise OcError(R.MANIFEST_RECORD_INVALID, "expected an object", where=where)
    return value


def exact(value: Any) -> Any:
    """The canonical form of a parsed value: decimals and large integers as strings."""
    if isinstance(value, Decimal):
        return format(value, "f") if value.is_finite() else str(value)
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if isinstance(value, int):
        return value if abs(value) <= MAX_SAFE_INTEGER else str(value)
    if isinstance(value, list):
        return [exact(item) for item in value]
    return {key: exact(item) for key, item in value.items()}


def sha256_ref(value: Any, where: str) -> str:
    """A bare website digest as an oc digest."""
    if not isinstance(value, str) or not HEX64.fullmatch(value):
        raise OcError(R.MANIFEST_RECORD_INVALID, "not a SHA-256 digest", where=where)
    return f"sha256:{value}"


def text_or_none(value: Any) -> str | None:
    return None if value is None or value == "" else str(value)
