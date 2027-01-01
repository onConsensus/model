"""Inspect an archive in memory before any of it is used.

Nothing is written to disk. An archive with one bad member is refused whole.
"""

from __future__ import annotations

import bz2
import gzip
import io
import lzma
import tarfile
import unicodedata
import zipfile
import zlib
from collections.abc import Generator
from dataclasses import dataclass
from typing import IO, cast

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
    max_container_overhead: int = 32 * 1024 * 1024


def looks_like_archive(name: str, data: bytes) -> bool:
    """By content or by name. EPUB and Office files are ZIP archives and count."""
    return (
        data.startswith(_MAGIC) or data[257:262] == b"ustar" or name.casefold().endswith(_SUFFIXES)
    )


def _zip_members(data: bytes) -> Generator[tuple[str, int, IO[bytes] | None]]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for info in archive.infolist():
            if info.flag_bits & 0x1 or info.compress_type not in (
                zipfile.ZIP_STORED,
                zipfile.ZIP_DEFLATED,
            ):
                raise OcError(R.SANDBOX_ARCHIVE_INVALID, "unsupported ZIP member encoding")
            kind = (info.external_attr >> 16) & 0o170000
            if kind not in (0, 0o100000, 0o040000):
                raise OcError(R.SANDBOX_ARCHIVE_ESCAPE, "a link or special file")
            if info.orig_filename != info.filename:
                raise OcError(R.SANDBOX_ARCHIVE_ESCAPE, "an ambiguous member name")
            if info.is_dir():
                if info.file_size != 0:
                    raise OcError(R.SANDBOX_ARCHIVE_INVALID, "a directory carries content")
                yield info.filename.removesuffix("/"), 0, None
                continue
            if kind == 0o040000:
                raise OcError(R.SANDBOX_ARCHIVE_INVALID, "a directory has a file name")
            with archive.open(info) as stream:
                yield info.filename, info.file_size, stream


class _BoundedTar:
    """Bound the stream tarfile sees, including headers and metadata records."""

    def __init__(
        self, stream: io.BytesIO | gzip.GzipFile | bz2.BZ2File | lzma.LZMAFile, ceiling: int
    ) -> None:
        self._stream = stream
        self._remaining = ceiling

    def read(self, size: int) -> bytes:
        data = self._stream.read(min(size, self._remaining + 1))
        self._remaining -= len(data)
        if self._remaining < 0:
            raise OcError(R.SANDBOX_ARCHIVE_LIMIT, "the TAR container exceeds its limit")
        return data


def _decompress_tar(data: bytes) -> io.BytesIO | gzip.GzipFile | bz2.BZ2File | lzma.LZMAFile:
    raw = io.BytesIO(data)
    if data.startswith(b"\x1f\x8b"):
        return gzip.GzipFile(fileobj=raw)
    if data.startswith(b"BZh"):
        return bz2.BZ2File(raw)
    if data.startswith(b"\xfd7zXZ\x00"):
        return lzma.LZMAFile(raw)
    return raw


def _tar_members(data: bytes, ceiling: int) -> Generator[tuple[str, int, IO[bytes] | None]]:
    with _decompress_tar(data) as stream:
        limited = _BoundedTar(stream, ceiling)
        # The streaming reader only calls read(size) on its input.
        with tarfile.open(
            fileobj=cast(IO[bytes], limited), mode="r|", encoding="utf-8", errors="strict"
        ) as archive:
            for info in archive:
                if info.isdir() and info.size == 0:
                    yield info.name, 0, None
                elif info.isreg() and (member := archive.extractfile(info)) is not None:
                    with member:
                        yield info.name, info.size, member
                else:
                    raise OcError(R.SANDBOX_ARCHIVE_ESCAPE, "a link or special file")
        # A TAR end marker may precede the compressed checksum trailer.
        while limited.read(64 * 1024):
            pass


class _ArchivePaths:
    """Keep regular files distinct from directory names and parent paths."""

    def __init__(self) -> None:
        self._entries: set[tuple[str, ...]] = set()
        self._files: set[tuple[str, ...]] = set()
        self._folders: set[tuple[str, ...]] = set()
        self._spellings: dict[tuple[str, ...], tuple[str, ...]] = {}

    def add(self, path: str, *, directory: bool) -> None:
        if len(path.encode("utf-8")) > 4096 or path.count("/") >= 64:
            raise OcError(R.SANDBOX_ARCHIVE_LIMIT, "member path exceeds the size or depth limit")
        spelling = tuple(path.split("/"))
        key = tuple(unicodedata.normalize("NFC", part).casefold() for part in spelling)
        parents = [key[:end] for end in range(1, len(key))]
        if (
            key in self._entries
            or any(p in self._files for p in parents)
            or (not directory and key in self._folders)
        ):
            raise OcError(R.SANDBOX_ARCHIVE_INVALID, "conflicting member paths")
        for end, prefix in enumerate([*parents, key], 1):
            if self._spellings.setdefault(prefix, spelling[:end]) != spelling[:end]:
                raise OcError(R.SANDBOX_ARCHIVE_INVALID, "ambiguous member paths")
        self._entries.add(key)
        self._folders.update(parents)
        (self._folders if directory else self._files).add(key)


def read_archive(data: bytes, limits: ArchiveLimits | None = None) -> dict[str, bytes]:
    """Members of a ZIP or TAR archive by path, or OcError."""
    limits = limits or ArchiveLimits()
    ceiling = limits.max_total_bytes + limits.max_container_overhead
    if len(data) > ceiling:
        raise OcError(R.SANDBOX_ARCHIVE_LIMIT, "the archive container exceeds its limit")
    members = _zip_members(data) if data.startswith(_MAGIC[:3]) else _tar_members(data, ceiling)
    found: dict[str, bytes] = {}
    paths = _ArchivePaths()
    count = total = 0
    try:
        for name, size, stream in members:
            count += 1
            if count > limits.max_members:
                raise OcError(R.SANDBOX_ARCHIVE_LIMIT, "too many members")
            try:
                path = safe_relpath(name).as_posix()
            except OcError:
                raise OcError(R.SANDBOX_ARCHIVE_ESCAPE, "a member leaves the archive") from None
            paths.add(path, directory=stream is None)
            if stream is None:
                continue
            # Validate both the declared and the actual member length.
            allowed = min(limits.max_member_bytes, limits.max_total_bytes - total)
            if size > allowed:
                raise OcError(R.SANDBOX_ARCHIVE_LIMIT, "the archive expands beyond the limit")
            content = stream.read(allowed + 1)
            if len(content) > allowed:
                raise OcError(R.SANDBOX_ARCHIVE_LIMIT, "the archive expands beyond the limit")
            if len(content) != size:
                raise OcError(R.SANDBOX_ARCHIVE_INVALID, "member length differs from its header")
            total += len(content)
            if looks_like_archive(path, content):
                raise OcError(R.SANDBOX_ARCHIVE_NESTED, "an archive inside the archive")
            found[path] = content
    except (tarfile.TarError, zipfile.BadZipFile, lzma.LZMAError, zlib.error,
            EOFError, OSError, ValueError,
            NotImplementedError, RuntimeError):  # fmt: skip
        raise OcError(R.SANDBOX_ARCHIVE_INVALID, "not a readable archive") from None
    finally:
        members.close()
    return found
