"""Turn a writer's files into a proposed diff. Nothing is ever applied."""

from __future__ import annotations

import difflib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from oc.core.canonical import digest_bytes
from oc.core.contracts import SCHEMA_VERSION
from oc.core.errors import OcError, Reason
from oc.core.paths import read_below, safe_relpath
from oc.core.schema import validate
from oc.sandbox.reasons import SandboxReason as R

# Paths no automated proposal may touch in the website repository: the records
# that results are judged against, and the machinery that enforces the checks.
# A task can add to this list. Nothing can take from it.
PROTECTED = (
    ".git",
    "**/.git",
    "**/.git/**",
    ".github/**",
    "LICENSE*",
    "_data/embargoes*.yml",
    "_data/experiment_evidence.json",
    "_data/research_editions.json",
    "_data/research_revisions.yml",
    "methodology/*/protocol/**",
    "methodology/**/oracle*",
    "methodology/**/oracle*/**",
    "methodology/*/result.json",
    "methodology/editions/**",
    "methodology/evidence/**",
    "signatures/**",
    "timestamps/**",
    "tests/*/baselines/**",
    "**/*.ots",
)


@cache
def _glob(pattern: str) -> re.Pattern[str]:
    out = ""
    for part in re.split(r"(\*\*/|\*\*|\*)", pattern):
        out += {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*"}.get(part, re.escape(part))
    # Ignoring case refuses more on every system and matches case-insensitive disks.
    return re.compile(out, re.IGNORECASE)


def matches(pattern: str, path: str) -> bool:
    """`*` stays within one path segment; `**` crosses segments."""
    return _glob(pattern).fullmatch(path) is not None


@dataclass(frozen=True, slots=True)
class Proposal:
    base_revision: str
    files: tuple[tuple[str, str | None, str], ...]  # path, old digest, new digest
    diff: str

    def to_dict(self) -> dict[str, Any]:
        data = {
            "schema_version": SCHEMA_VERSION,
            "base_revision": self.base_revision,
            "files": [
                {"path": path, "before": before, "after": after}
                for path, before, after in self.files
            ],
            "diff": self.diff,
            "diff_digest": digest_bytes(self.diff.encode()),
            "applied": False,
        }
        validate(data, "v1/sandbox/proposal.schema.json")
        return data


def _lines(data: bytes, path: str) -> list[str]:
    if len(data) > 512 * 1024 or data.count(b"\n") > 4096:
        raise OcError(R.SANDBOX_OUTPUT_LIMIT, "input exceeds the text diff limit", where=path)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise OcError(R.SANDBOX_PROPOSAL_INVALID, "not a text file", where=path) from None
    if "\0" in text or "\r" in text:
        raise OcError(R.SANDBOX_PROPOSAL_INVALID, "not an LF text file", where=path)
    return [line + "\n" for line in text.split("\n")[:-1]] + (
        [text.rsplit("\n", 1)[-1]] if text and not text.endswith("\n") else []
    )


def _file_diff(path: str, before: list[str] | None, after: list[str]) -> str:
    lines = difflib.unified_diff(
        before or [], after, "/dev/null" if before is None else f"a/{path}", f"b/{path}"
    )
    out = f"diff --git a/{path} b/{path}\n"
    if before is None:
        out += "new file mode 100644\n"
        if not after:
            out += "index 0000000..e69de29\n"  # git needs this for an empty file
    for line in lines:
        out += line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
    return out


def build_proposal(
    source: Path,
    base_revision: str,
    changed: Mapping[str, bytes],
    *,
    scope: Sequence[str],
    protected: Sequence[str] = (),
    max_diff_bytes: int | None = None,
) -> Proposal:
    """Compare `changed` with `source` and return a diff `git apply` accepts.

    Every path must be inside `scope` and outside the protected list. Deletions
    and binary files are not supported and have to be made by a person.
    """
    files: list[tuple[str, str | None, str]] = []
    delta: list[str] = []
    size = 0
    allowed = [safe_relpath(item).parts for item in scope]
    for path in sorted(changed):
        parts = safe_relpath(path).parts
        # Names git would have to quote make a diff ambiguous to read.
        if not re.fullmatch(r"[\w.@+/-]+", path, re.ASCII):
            raise OcError(R.SANDBOX_PROPOSAL_INVALID, "unsupported character in a path")
        if any(matches(pattern, path) for pattern in (*PROTECTED, *protected)):
            raise OcError(R.SANDBOX_PATH_PROTECTED, "a protected path was changed", where=path)
        if not any(parts[: len(prefix)] == prefix for prefix in allowed):
            raise OcError(R.SANDBOX_PATH_NOT_LEASED, "outside the lease's scope", where=path)
        after = changed[path]
        try:
            before: bytes | None = read_below(source, path)
        except OcError as error:
            if error.code is not Reason.SOURCE_MISSING or (source / path).exists():
                raise
            if any((source / parent).is_file() for parent in safe_relpath(path).parents):
                raise OcError(
                    R.SANDBOX_PROPOSAL_INVALID, "a parent of the path is a file", where=path
                ) from None
            before = None
        if before == after:
            continue
        old_lines = None if before is None else _lines(before, path)
        diff = _file_diff(path, old_lines, _lines(after, path))
        size += len(diff.encode())
        if max_diff_bytes is not None and size > max_diff_bytes:
            raise OcError(R.SANDBOX_OUTPUT_LIMIT, "the proposed diff exceeds its limit")
        delta.append(diff)
        files.append((path, None if before is None else digest_bytes(before), digest_bytes(after)))
    return Proposal(base_revision, tuple(files), "".join(delta))
