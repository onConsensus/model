"""Read-only views of a repository at one exact revision."""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from oc.core.canonical import digest_bytes
from oc.core.errors import OcError, Reason
from oc.core.paths import MAX_SOURCE_BYTES, read_below, safe_relpath
from oc.engineering.reasons import EngineeringReason as R


class Source(Protocol):
    """`files` maps each regular file to its content address."""

    revision: str
    files: dict[str, str]
    skipped: tuple[str, ...]  # links and submodules: listed, never followed

    def read(self, path: str) -> bytes: ...


class DirectorySource:
    """A synthetic fixture. A working tree has no exact revision, so it is refused."""

    def __init__(self, root: Path, revision: str) -> None:
        if not re.fullmatch(r"fixture:[a-z0-9][a-z0-9.-]{0,63}", revision):
            raise OcError(R.ENGINEERING_REVISION_INVALID, "a directory needs a fixture revision")
        self.revision = revision
        self._root = root
        self.files = {}
        skipped = []
        for path in sorted(root.rglob("*")):
            name = path.relative_to(root).as_posix()
            if path.is_symlink():
                skipped.append(name)
            elif path.is_file():
                self.files[name] = digest_bytes(read_below(root, name))
        self.skipped = tuple(skipped)

    def read(self, path: str) -> bytes:
        if path not in self.files:
            raise OcError(R.ENGINEERING_FILE_UNKNOWN, "no such file at this revision", where=path)
        data = read_below(self._root, path)
        if digest_bytes(data) != self.files[path]:
            raise OcError(Reason.DIGEST_MISMATCH, "the file changed while it was read", where=path)
        return data


class GitSource:
    """Objects of one commit in a local clone. No checkout, hook, filter or fetch runs."""

    def __init__(self, repository: Path, commit: str) -> None:
        if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit):
            raise OcError(R.ENGINEERING_REVISION_INVALID, "a full commit ID is required")
        self._repository = repository
        if self._git("cat-file", "-t", commit).strip() != b"commit":
            raise OcError(R.ENGINEERING_REVISION_INVALID, "the object is not a commit")
        self.revision = f"git:{commit}"
        self.files = {}
        skipped = []
        for entry in self._git("ls-tree", "-r", "-z", "--full-tree", commit).split(b"\0")[:-1]:
            meta, _, raw = entry.partition(b"\t")
            mode, _, oid = meta.decode("ascii").split()
            name = raw.decode("utf-8", "backslashreplace")
            try:
                safe_relpath(name)
            except OcError:
                skipped.append(ascii(name)[1:-1].replace("\\", "/"))
                continue
            if mode in ("100644", "100755"):
                self.files[name] = f"git:{oid}"
            else:
                skipped.append(name)
        self.skipped = tuple(sorted(skipped))
        self._cache: dict[str, bytes] = {}
        self._unavailable: set[str] = set()

    def _git(self, *args: str, stdin: bytes | None = None) -> bytes:
        env = {
            "PATH": os.environ.get("PATH", os.defpath),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_TERMINAL_PROMPT": "0",
        }
        # The repository may belong to another user: only its objects are read.
        safe = ("-c", "safe.directory=*", "-c", "core.fsmonitor=false")
        try:
            done = subprocess.run(  # noqa: S603 - fixed program, arguments are not a shell line
                ["git", "-C", str(self._repository), *safe, *args],  # noqa: S607
                input=stdin,
                capture_output=True,
                env=env,
                check=False,
                timeout=300,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise OcError(R.ENGINEERING_REPOSITORY_UNAVAILABLE, "git did not run") from None
        if done.returncode != 0:
            raise OcError(R.ENGINEERING_REPOSITORY_UNAVAILABLE, "git could not read the objects")
        return done.stdout

    def load(self, paths: Sequence[str]) -> None:
        """Read many files with one process."""
        wanted = [
            p
            for p in paths
            if p in self.files and p not in self._cache and p not in self._unavailable
        ]
        if not wanted:
            return
        oids = "".join(self.files[p].removeprefix("git:") + "\n" for p in wanted)
        out, at = self._git("cat-file", "--batch", stdin=oids.encode("ascii")), 0
        for path in wanted:
            end = out.find(b"\n", at)
            if end < 0:
                raise OcError(
                    R.ENGINEERING_REPOSITORY_UNAVAILABLE, "git returned an incomplete batch"
                )
            head = out[at:end].split()
            if len(head) == 2 and head[1] == b"missing":
                self._unavailable.add(path)
                at = end + 1
                continue
            if len(head) != 3 or head[1] != b"blob" or not head[2].isdigit():
                raise OcError(
                    R.ENGINEERING_REPOSITORY_UNAVAILABLE, "git returned an invalid object header"
                )
            size = int(head[2])
            if out[end + size + 1 : end + size + 2] != b"\n":
                raise OcError(
                    R.ENGINEERING_REPOSITORY_UNAVAILABLE, "git returned an incomplete object"
                )
            if size <= MAX_SOURCE_BYTES:
                self._cache[path] = out[end + 1 : end + 1 + size]
            at = end + size + 2

    def read(self, path: str) -> bytes:
        if path not in self.files:
            raise OcError(R.ENGINEERING_FILE_UNKNOWN, "no such file at this revision", where=path)
        self.load([path])
        if path in self._unavailable:
            raise OcError(
                R.ENGINEERING_FILE_UNAVAILABLE,
                "the blob is absent from the local snapshot",
                where=path,
            )
        if path not in self._cache:
            raise OcError(Reason.SOURCE_TOO_LARGE, "the file is too large", where=path)
        return self._cache[path]
