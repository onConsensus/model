"""Directories for private data, kept away from version control."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path

from oc.core.errors import OcError

IGNORED = (".oc", "var")  # both are in this repository's .gitignore


def private_directory(path: Path, refusal: StrEnum) -> Path:
    """Create `path` for this user only, or refuse one that Git could pick up."""
    directory = path.resolve()
    for parent in (directory, *directory.parents):
        if (parent / ".git").exists():
            inside = directory.relative_to(parent).parts
            if not inside or inside[0] not in IGNORED:
                raise OcError(refusal, "private data cannot be kept in a checkout")
            break
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return directory
