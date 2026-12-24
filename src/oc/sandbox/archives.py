"""Inspect an archive in memory before any of it is used.

Nothing is written to disk. An archive with one bad member is refused whole.
"""

from __future__ import annotations

import io
import tarfile
import unicodedata
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass

from oc.core.errors import OcError
from oc.core.paths import safe_relpath
from oc.sandbox.reasons import SandboxReason as R

_MAGIC = (
    b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08", b"\x1f\x8b", b"BZh", b"\xfd7zXZ\x00",
    b"7z\xbc\xaf\x27\x1c", b"Rar!\x1a\x07", b"\x28\xb5\x2f\xfd", b"\x04\x22\x4d\x18", b"!<arch>\n",
)  # fmt: skip
_SUFFIXES = (
    ".zip", ".tar", ".tgz", ".gz", ".bz2", ".xz", ".zst", ".7z", ".rar", ".jar", ".whl", ".lz4",
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class ArchiveLimits:
    max_members: int = 10_000
    max_member_bytes: int = 32 * 1024 * 1024
    max_total_bytes: int = 256 * 1024 * 1024


def looks_like_archive(name: str, data: bytes) -> bool:
    """By content or by name. EPUB and Office files are ZIP archives and count."""
    return (
        data.startswith(_MAGIC) or data[257:262] == b"ustar" or name.casefold().endswith(_SUFFIXES)
    )


def _zip_members(data: bytes) -> Iterator[tuple[str, io.BufferedIOBase | None]]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for info in archive.infolist():
            if info.flag_bits & 0x1:
                raise OcError(R.SANDBOX_ARCHIVE_INVALID, "an encrypted member")
            kind = (info.external_attr >> 16) & 0o170000
            if kind not in (0, 0o100000, 0o040000):
                raise OcError(R.SANDBOX_ARCHIVE_ESCAPE, "a link or special file")
            if info.orig_filename != info.filename:
                raise OcError(R.SANDBOX_ARCHIVE_ESCAPE, "an ambiguous member name")
            if info.is_dir():
                yield info.filename.removesuffix("/"), None
                continue
            with archive.open(info) as stream:
                yield info.filename, stream  # type: ignore[misc]


def _tar_members(data: bytes) -> Iterator[tuple[str, io.BufferedIOBase | None]]:
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as archive:
        for info in archive:
            if info.isdir():
                yield info.name, None
            elif info.isreg() and (stream := archive.extractfile(info)) is not None:
                yield info.name, stream  # type: ignore[misc]
            else:
                raise OcError(R.SANDBOX_ARCHIVE_ESCAPE, "a link or special file")


def read_archive(data: bytes, limits: ArchiveLimits | None = None) -> dict[str, bytes]:
    """Members of a ZIP or TAR archive by path, or OcError."""
    limits = limits or ArchiveLimits()
    members = _zip_members(data) if data.startswith(_MAGIC[:3]) else _tar_members(data)
    found: dict[str, bytes] = {}
    seen: set[str] = set()
    count = total = 0
    try:
        for name, stream in members:
            count += 1
            if count > limits.max_members:
                raise OcError(R.SANDBOX_ARCHIVE_LIMIT, "too many members")
            try:
                path = safe_relpath(name).as_posix()
            except OcError:
                raise OcError(R.SANDBOX_ARCHIVE_ESCAPE, "a member leaves the archive") from None
            if stream is None:
                continue
            key = unicodedata.normalize("NFC", path).casefold()
            if key in seen:
                raise OcError(R.SANDBOX_ARCHIVE_INVALID, "two members have the same path")
            seen.add(key)
            # The size in the header is a claim. Read one byte more than allowed.
            allowed = min(limits.max_member_bytes, limits.max_total_bytes - total)
            content = stream.read(allowed + 1)
            if len(content) > allowed:
                raise OcError(R.SANDBOX_ARCHIVE_LIMIT, "the archive expands beyond the limit")
            total += len(content)
            if looks_like_archive(path, content):
                raise OcError(R.SANDBOX_ARCHIVE_NESTED, "an archive inside the archive")
            found[path] = content
    except (tarfile.TarError, zipfile.BadZipFile, zlib.error, EOFError, OSError, ValueError,
            NotImplementedError, RuntimeError):  # fmt: skip
        raise OcError(R.SANDBOX_ARCHIVE_INVALID, "not a readable archive") from None
    return found
