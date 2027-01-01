"""Separate directories, and digests of whole trees."""

from __future__ import annotations

import os
import stat
import tempfile
import unicodedata
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from oc.core.canonical import digest_bytes, digest_object
from oc.core.errors import OcError, Reason
from oc.core.paths import read_below, read_verified, safe_relpath
from oc.sandbox.reasons import SandboxReason as R

MAX_TREE_FILES = 200_000
MAX_STAGED_BYTES = 256 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class Layout:
    """The four places a job may touch. None may contain or link to another.

    `source` is only ever read. `scratch` is the writer's own checkout.
    `artifacts` receives verified output. `state` holds leases and receipts and
    is never shown to a worker.
    """

    source: Path
    scratch: Path
    artifacts: Path
    state: Path

    def __post_init__(self) -> None:
        resolved: list[Path] = []
        for name in ("source", "scratch", "artifacts", "state"):
            path: Path = getattr(self, name)
            if not path.is_absolute() or path.is_symlink() or not path.is_dir():
                raise OcError(
                    R.SANDBOX_LAYOUT_INVALID, "must be an existing absolute directory", where=name
                )
            canonical = path.resolve()
            resolved.append(canonical)
            object.__setattr__(self, name, canonical)
        for index, left in enumerate(resolved):
            for right in resolved[index + 1 :]:
                if (
                    left.is_relative_to(right)
                    or right.is_relative_to(left)
                    or any(left.samefile(parent) for parent in right.parents)
                    or any(right.samefile(parent) for parent in left.parents)
                    or left.samefile(right)
                ):
                    raise OcError(R.SANDBOX_LAYOUT_INVALID, "two directories overlap")


@dataclass(frozen=True, slots=True)
class TreeEntry:
    path: str
    kind: str  # "file", "exec" or "link"
    digest: str


def list_tree(root: Path, *, allowed: Mapping[str, str] | None = None) -> list[TreeEntry]:
    """Every file below `root` in path order. A top-level `.git` is left out.

    Links are recorded by target and not followed. Anything that is not a file,
    directory or link is refused, as is a name that has no UTF-8 form.
    """
    entries: list[TreeEntry] = []
    scanned = total = 0

    def fail(error: OSError) -> None:
        raise OcError(Reason.SOURCE_MISSING, "a directory cannot be read") from None

    for directory, names, files in os.walk(root, onerror=fail):
        here = Path(directory)
        if allowed is not None:
            scanned += len(names) + len(files)
            if scanned > MAX_TREE_FILES:
                raise OcError(Reason.SOURCE_TOO_LARGE, "too many snapshot entries")
            seen = set()
            for name in (*names, *files):
                folded = unicodedata.normalize("NFC", name).casefold()
                if folded == ".git" or folded in seen:
                    raise OcError(
                        R.SANDBOX_SOURCE_NOT_AUTHORIZED,
                        "ambiguous name or Git metadata in snapshot",
                    )
                seen.add(folded)
        if here == root and ".git" in names:
            names.remove(".git")
        links = [name for name in names if (here / name).is_symlink()]
        for name in [*links, *files]:
            path = here / name
            relative = path.relative_to(root).as_posix()
            try:
                relative.encode()
            except UnicodeEncodeError:
                raise OcError(Reason.PATH_ESCAPE, "a file name is not UTF-8") from None
            mode = path.lstat().st_mode
            if allowed is not None and (relative not in allowed or not stat.S_ISREG(mode)):
                raise OcError(
                    R.SANDBOX_SOURCE_NOT_AUTHORIZED, "unlisted or non-regular file in snapshot"
                )
            if stat.S_ISLNK(mode):
                target = os.fsencode(path.readlink())
                entries.append(TreeEntry(relative, "link", digest_bytes(target)))
            elif stat.S_ISREG(mode):
                if relative == ".git":  # the pointer file of a worktree
                    continue
                kind = "exec" if mode & 0o111 else "file"
                data = (
                    read_verified(root, relative, allowed[relative])
                    if allowed is not None
                    else read_below(root, relative)
                )
                if allowed is not None:
                    total += len(data)
                    if total > MAX_STAGED_BYTES:
                        raise OcError(
                            Reason.SOURCE_TOO_LARGE, "the snapshot exceeds its byte limit"
                        )
                entries.append(TreeEntry(relative, kind, digest_bytes(data)))
            else:
                raise OcError(Reason.PATH_ESCAPE, "not a regular file", where=relative)
            if len(entries) > MAX_TREE_FILES:
                raise OcError(Reason.SOURCE_TOO_LARGE, "too many files in the tree")
    if allowed is not None and len(entries) != len(allowed):
        raise OcError(R.SANDBOX_SOURCE_NOT_AUTHORIZED, "an authorized source is missing")
    return sorted(entries, key=lambda entry: entry.path)


def tree_digest(root: Path, *, allowed: Mapping[str, str] | None = None) -> str:
    return _digest(list_tree(root, allowed=allowed))


def _digest(entries: list[TreeEntry]) -> str:
    body: list[Any] = [[entry.path, entry.kind, entry.digest] for entry in entries]
    return digest_object("tree", body)


@contextmanager
def stage_source(
    layout: Layout,
    allowed: Mapping[str, str],
    expected: str,
) -> Iterator[Path]:
    """Take a private byte-verified copy of an authorized regular-file snapshot."""
    entries = list_tree(layout.source, allowed=allowed)
    if _digest(entries) != expected:
        raise OcError(R.SANDBOX_SOURCE_CHANGED, "the source is not the tree the job names")
    with tempfile.TemporaryDirectory(prefix="input-", dir=layout.state) as directory:
        root = Path(directory)
        for entry in entries:
            target = root / safe_relpath(entry.path)
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            data = read_verified(layout.source, entry.path, entry.digest)
            with target.open("xb") as stream:
                stream.write(data)
            target.chmod(0o500 if entry.kind == "exec" else 0o400)
        yield root
