"""Keep private reports on this machine, outside version control."""

from __future__ import annotations

import fcntl
import os
import stat
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from oc.core.canonical import MAX_DOCUMENT_BYTES, loads, pretty
from oc.core.errors import OcError
from oc.core.paths import read_below
from oc.recovery.reasons import RecoveryReason as R
from oc.recovery.reconcile import check_report, report_digest
from oc.rights.private import private_directory


class PrivateState:
    """A directory of reports, each named by its digest and never overwritten."""

    def __init__(self, directory: Path) -> None:
        if directory.is_symlink():
            raise OcError(R.RECOVERY_STATE_UNSAFE, "the state directory is a symbolic link")
        self._directory = private_directory(directory, R.RECOVERY_STATE_UNSAFE)
        info = self._directory.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise OcError(R.RECOVERY_STATE_UNSAFE, "the state directory must be private")

    @contextmanager
    def lock(self) -> Iterator[None]:
        """One dry run at a time, so two cannot propose the same candidate."""
        try:
            handle = os.open(
                self._directory / ".lock",
                os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
                0o600,
            )
        except OSError:
            raise OcError(R.RECOVERY_STATE_UNSAFE, "the state lock cannot be opened") from None
        try:
            if not stat.S_ISREG(os.fstat(handle).st_mode):
                raise OcError(R.RECOVERY_STATE_UNSAFE, "the state lock is not a regular file")
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield
        finally:
            os.close(handle)

    def reports(self) -> list[dict[str, Any]]:
        found = []
        for path in sorted(self._directory.glob("*.json")):
            try:
                report = loads(read_below(self._directory, path.name, limit=MAX_DOCUMENT_BYTES))
            except OcError:
                raise OcError(R.RECOVERY_STATE_DAMAGED, "a stored report cannot be read") from None
            if not isinstance(report, dict) or f"sha256:{path.stem}" != report_digest(report):
                raise OcError(R.RECOVERY_STATE_DAMAGED, "a stored report was changed")
            check_report(report)
            found.append(report)
        return found

    def save(self, report: Mapping[str, Any]) -> None:
        """All of the report or none of it, even if the process stops here."""
        check_report(report)
        target = self._directory / (report_digest(report).removeprefix("sha256:") + ".json")
        content = pretty(dict(report)).encode()
        # Refuse a report that the state reader could not reopen on a retry.
        if len(content) > MAX_DOCUMENT_BYTES:
            raise OcError(R.RECOVERY_STATE_UNSAFE, "the report exceeds the state size limit")
        handle, name = tempfile.mkstemp(prefix=".partial-", dir=self._directory)
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                target.hardlink_to(name)
            except FileExistsError:
                try:
                    existing = loads(
                        read_below(self._directory, target.name, limit=MAX_DOCUMENT_BYTES)
                    )
                except OcError:
                    raise OcError(
                        R.RECOVERY_STATE_DAMAGED, "the existing report cannot be read"
                    ) from None
                if not isinstance(existing, dict) or report_digest(existing) != report_digest(
                    report
                ):
                    raise OcError(
                        R.RECOVERY_STATE_DAMAGED, "the existing report does not match its digest"
                    ) from None
            directory = os.open(self._directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            Path(name).unlink(missing_ok=True)
