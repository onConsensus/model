"""Separate directories, and digests of whole trees."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from oc.core.canonical import digest_bytes, digest_object
from oc.core.errors import OcError, Reason
from oc.core.paths import read_below
from oc.sandbox.reasons import SandboxReason as R

MAX_TREE_FILES = 200_000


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
            resolved.append(path.resolve())
        for index, left in enumerate(resolved):
            for right in resolved[index + 1 :]:
                if left.is_relative_to(right) or right.is_relative_to(left):
                    raise OcError(R.SANDBOX_LAYOUT_INVALID, "two directories overlap")


@dataclass(frozen=True, slots=True)
class TreeEntry:
    path: str
    kind: str  # "file", "exec" or "link"
    digest: str


def list_tree(root: Path) -> list[TreeEntry]:
    """Every file below `root` in path order. A top-level `.git` is left out.

    Links are recorded by target and not followed. Anything that is not a file,
    directory or link is refused, as is a name that has no UTF-8 form.
    """
    entries: list[TreeEntry] = []

    def fail(error: OSError) -> None:
        raise OcError(Reason.SOURCE_MISSING, "a directory cannot be read") from None

    for directory, names, files in os.walk(root, onerror=fail):
        here = Path(directory)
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
            if stat.S_ISLNK(mode):
                target = os.fsencode(path.readlink())
                entries.append(TreeEntry(relative, "link", digest_bytes(target)))
            elif stat.S_ISREG(mode):
                if relative == ".git":  # the pointer file of a worktree
                    continue
                kind = "exec" if mode & 0o111 else "file"
                entries.append(TreeEntry(relative, kind, digest_bytes(read_below(root, relative))))
            else:
                raise OcError(Reason.PATH_ESCAPE, "not a regular file", where=relative)
            if len(entries) > MAX_TREE_FILES:
                raise OcError(Reason.SOURCE_TOO_LARGE, "too many files in the tree")
    return sorted(entries, key=lambda entry: entry.path)


def tree_digest(root: Path) -> str:
    body: list[Any] = [[e.path, e.kind, e.digest] for e in list_tree(root)]
    return digest_object("tree", body)
