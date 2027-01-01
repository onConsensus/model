"""Filesystem primitives for cooperating writers in a protected local directory."""

from __future__ import annotations

import fcntl
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from oc.core.errors import OcError
from oc.operations.reasons import OperationsReason as R

type FileVersion = tuple[int, int, int, int, int] | None


@contextmanager
def directory_lock(root: Path, *, shared: bool = False) -> Iterator[int]:
    """Lock a stable directory inode, including while files are atomically replaced."""
    descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
        yield descriptor
    finally:
        os.close(descriptor)


def file_version(path: Path) -> FileVersion:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise OcError(R.OPERATIONS_STATE_INVALID, "operations files must be regular files")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
