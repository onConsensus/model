"""One commit's tree: paths, modes, blob IDs and links that stay inside it."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from posixpath import dirname, join, normpath

from oc.core.errors import OcError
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
        self.entries: dict[str, Entry] = {}
        self.problems: dict[str, R] = {}
        links = dict[str, str]()
        for item in self._git("ls-tree", "-r", "-z", "--full-tree", commit).split(b"\0")[:-1]:
            meta, _, raw = item.partition(b"\t")
            mode, _, oid = meta.decode("ascii").split()
            name = raw.decode("utf-8", "backslashreplace")
            if name not in self.files and mode not in (LINK, SUBMODULE):
                self.problems[ascii(name)[1:-1].replace("\\", "/")] = R.INDEX_NAME_UNSAFE
                continue
            self.entries[name] = Entry(name, mode, f"git:{oid}")
            if mode == LINK:
                text = self._git("cat-file", "blob", oid).decode("utf-8", "backslashreplace")
                links[name] = text
        folders = {folder for path in self.files for folder in _above(path)}
        for name in links:
            try:
                target = self._follow(name, links, folders)
            except OcError as error:
                self.problems[name] = R(error.code)
                continue
            entry = self.entries[name]
            self.entries[name] = Entry(name, entry.mode, entry.blob, target)

    def _follow(self, name: str, links: dict[str, str], folders: set[str]) -> str:
        seen = set[str]()
        while name in links:
            text = links[name]
            target = normpath(join(dirname(name), text))
            if text.startswith("/") or target == ".." or target.startswith("../"):
                raise OcError(R.INDEX_LINK_ESCAPE, "a link leaves the repository")
            if name in seen:
                raise OcError(R.INDEX_LINK_BROKEN, "links form a loop")
            seen.add(name)
            name = target
        if name in self.files:
            return name
        if name in folders:
            return name + "/"
        raise OcError(R.INDEX_LINK_BROKEN, "a link leads nowhere")

    def require_current(self, ref: str) -> None:
        """Refuse this revision unless `ref` still points at it in the local clone."""
        if not re.fullmatch(r"refs/[A-Za-z0-9._/-]+", ref) or ".." in ref:
            raise OcError(R.INDEX_REVISION_STALE, "a full ref name is required")
        now = self._git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}")
        if self.revision != "git:" + now.decode("ascii").strip():
            raise OcError(R.INDEX_REVISION_STALE, "the ref has moved to another commit")


def _above(path: str) -> list[str]:
    parts = path.split("/")
    return ["/".join(parts[:n]) for n in range(1, len(parts))]
