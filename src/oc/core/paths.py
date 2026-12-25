"""Paths and bounded, digest-checked reads."""

from __future__ import annotations

import os
import stat
from pathlib import Path, PurePosixPath

from oc.core.canonical import digest_bytes
from oc.core.errors import OcError, Reason

MAX_SOURCE_BYTES = 32 * 1024 * 1024


def safe_relpath(text: str) -> PurePosixPath:
    """A relative POSIX path that cannot leave its root, or PATH_ESCAPE."""
    path = PurePosixPath(text)
    if (
        not text
        or text != path.as_posix()
        or path.is_absolute()
        or "\\" in text
        or any(ord(char) < 32 for char in text)
        or any(part in ("..", ".") for part in path.parts)
        or path.parts == ()
    ):
        raise OcError(Reason.PATH_ESCAPE, "not a safe relative path")
    return path


def read_below(root: Path, relative: str, *, limit: int = MAX_SOURCE_BYTES) -> bytes:
    """Read a regular file below `root` without following any symbolic link.

    Each component is opened relative to the previous one with O_NOFOLLOW, so a
    link swapped in during the read cannot redirect it.
    """
    parts = safe_relpath(relative).parts
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
    directory = -1
    try:
        directory = os.open(root, os.O_RDONLY | os.O_CLOEXEC | os.O_DIRECTORY)
        for part in parts[:-1]:
            child = os.open(part, flags | os.O_DIRECTORY, dir_fd=directory)
            os.close(directory)
            directory = child
        # O_NONBLOCK: opening a FIFO must not wait for a writer.
        handle = os.open(parts[-1], flags | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(handle, "rb") as stream:
            if not stat.S_ISREG(os.fstat(handle).st_mode):
                raise OcError(Reason.PATH_ESCAPE, "not a regular file", where=relative)
            data = stream.read(limit + 1)
    except FileNotFoundError:
        raise OcError(Reason.SOURCE_MISSING, "file not found", where=relative) from None
    except OSError as error:
        code = Reason.PATH_ESCAPE if path_has_link(root, parts) else Reason.SOURCE_MISSING
        raise OcError(code, error.strerror or "unreadable", where=relative) from None
    finally:
        if directory >= 0:
            os.close(directory)
    if len(data) > limit:
        raise OcError(Reason.SOURCE_TOO_LARGE, f"larger than {limit} bytes", where=relative)
    return data


def path_has_link(root: Path, parts: tuple[str, ...]) -> bool:
    current = root
    for part in parts:
        current = current / part
        if current.is_symlink():
            return True
    return False


def read_verified(root: Path, relative: str, digest: str) -> bytes:
    data = read_below(root, relative)
    if digest_bytes(data) != digest:
        raise OcError(Reason.DIGEST_MISMATCH, "content differs from the reference", where=relative)
    return data


def line_span(data: bytes, start: int, end: int) -> bytes:
    """Exact bytes of lines start..end (1-based, inclusive, split at LF)."""
    lines = data.split(b"\n")
    if lines[-1] == b"":
        lines.pop()
    if start < 1 or end < start or end > len(lines):
        raise OcError(Reason.LOCATOR_INVALID, "line span is outside the source")
    return b"\n".join(lines[start - 1 : end])
