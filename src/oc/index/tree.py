"""One commit's tree: paths, modes, blob IDs and links that stay inside it."""

from __future__ import annotations

import hashlib
import re
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from oc.core.errors import OcError, Reason
from oc.core.paths import MAX_SOURCE_BYTES, safe_relpath
from oc.engineering.reasons import EngineeringReason
from oc.engineering.sources import GitSource
from oc.index.reasons import IndexReason as R

LINK, SUBMODULE = "120000", "160000"


@dataclass(frozen=True, slots=True)
class Entry:
    """`target` is where a link leads inside the tree; a directory ends in `/`."""

    path: str
    mode: str
    blob: str
    target: str | None = None


class Tree(GitSource):
    """Adds modes and links to the plain files that GitSource lists."""

    def __init__(self, repository: Path, commit: str) -> None:
        super().__init__(repository, commit)
        resolved = self._git("rev-parse", "--verify", "--end-of-options", commit).strip()
        if resolved != commit.encode("ascii"):
            raise OcError(
                EngineeringReason.ENGINEERING_REVISION_INVALID, "a full commit ID is required"
            )
        self.entries: dict[str, Entry] = {}
        self.problems: dict[str, R] = {}
        links = dict[str, str]()
        for item in self._git("ls-tree", "-r", "-z", "--full-tree", commit).split(b"\0")[:-1]:
            meta, _, raw = item.partition(b"\t")
            mode, _, oid = meta.decode("ascii").split()
            try:
                name = raw.decode("utf-8")
                safe_relpath(name)
            except (UnicodeDecodeError, OcError):
                label = raw.decode("utf-8", "backslashreplace")
                self.problems[ascii(label)[1:-1].replace("\\", "/")] = R.INDEX_NAME_UNSAFE
                self.files.pop(label, None)
                continue
            self.entries[name] = Entry(name, mode, f"git:{oid}")
            if mode == LINK:
                try:
                    if int(self._git("cat-file", "-s", oid)) > 4096:
                        self.problems[name] = R.INDEX_LINK_BROKEN
                        continue
                    links[name] = self._git("cat-file", "blob", oid).decode("utf-8")
                except OcError:
                    self.problems[name] = R.INDEX_BLOB_UNAVAILABLE
                except UnicodeDecodeError:
                    self.problems[name] = R.INDEX_LINK_BROKEN
        folders = {folder for path in self.entries for folder in _above(path)}
        for name in links:
            try:
                target = self._follow(name, links, folders)
            except OcError as error:
                self.problems[name] = R(error.code)
                continue
            entry = self.entries[name]
            self.entries[name] = Entry(name, entry.mode, entry.blob, target)

    def _follow(self, name: str, links: dict[str, str], folders: set[str]) -> str:
        pending = deque(name.split("/"))
        parts: list[str] = []
        followed = 0
        while pending:
            part = pending.popleft()
            if part == "..":
                if not parts:
                    raise OcError(R.INDEX_LINK_ESCAPE, "a link leaves the repository")
                parts.pop()
            elif part not in ("", "."):
                candidate = "/".join((*parts, part))
                if candidate in links:
                    followed += 1
                    text = links[candidate]
                    if text.startswith("/"):
                        raise OcError(R.INDEX_LINK_ESCAPE, "a link leaves the repository")
                    if followed > 40 or not text or "\\" in text or any(ord(c) < 32 for c in text):
                        raise OcError(R.INDEX_LINK_BROKEN, "a link cannot be resolved")
                    pending.extendleft(reversed(text.split("/")))
                elif candidate in folders or (candidate in self.files and not pending):
                    parts.append(part)
                else:
                    raise OcError(R.INDEX_LINK_BROKEN, "a link leads nowhere")
        target = "/".join(parts)
        return target if target in self.files else target + "/"

    def blob_sizes(self, paths: Iterable[str]) -> dict[str, int | None]:
        """Get sizes locally before reading payloads. Missing objects stay unknown."""
        wanted = sorted({self.files[path] for path in paths})
        if not wanted:
            return {}
        queries = "".join(f"{blob.removeprefix('git:')}\n" for blob in wanted)
        output = self._git("cat-file", "--batch-check", stdin=queries.encode("ascii"))
        sizes = {}
        for blob, line in zip(wanted, output.splitlines(), strict=True):
            fields = line.split()
            sizes[blob] = int(fields[2]) if len(fields) == 3 and fields[1] == b"blob" else None
        return sizes

    def read(self, path: str) -> bytes:
        if path in self.files and path not in self._cache and path not in self._unavailable:
            size = self.blob_sizes((path,))[self.files[path]]
            if size is None:
                self._unavailable.add(path)
            elif size > MAX_SOURCE_BYTES:
                raise OcError(Reason.SOURCE_TOO_LARGE, "the file is too large", where=path)
        data = super().read(path)
        oid = self.files[path].removeprefix("git:")
        algorithm = "sha1" if len(oid) == 40 else "sha256"
        digest = hashlib.new(
            algorithm, f"blob {len(data)}\0".encode("ascii"), usedforsecurity=False
        )
        digest.update(data)
        if digest.hexdigest() != oid:
            raise OcError(Reason.DIGEST_MISMATCH, "Git blob bytes differ from their ID", where=path)
        return data

    def require_current(self, ref: str) -> None:
        """Refuse this revision unless `ref` still points at it in the local clone."""
        if not re.fullmatch(r"refs/[A-Za-z0-9._/-]+", ref) or ".." in ref:
            raise OcError(R.INDEX_REVISION_STALE, "a full ref name is required")
        try:
            now = self._git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}")
        except OcError:
            raise OcError(R.INDEX_REVISION_STALE, "the ref cannot be verified") from None
        if self.revision != "git:" + now.decode("ascii").strip():
            raise OcError(R.INDEX_REVISION_STALE, "the ref has moved to another commit")


def _above(path: str) -> list[str]:
    parts = path.split("/")
    return ["/".join(parts[:n]) for n in range(1, len(parts))]
