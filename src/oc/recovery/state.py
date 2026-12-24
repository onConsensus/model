"""Keep private reports on this machine, outside version control."""

from __future__ import annotations

import fcntl
import os
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from oc.core.canonical import load_file, pretty
from oc.core.errors import OcError
from oc.recovery.reasons import RecoveryReason as R
from oc.recovery.reconcile import check_report, report_digest

_IGNORED = (".oc", "var")  # both are in this repository's .gitignore


class PrivateState:
    """A directory of reports, each named by its digest and never overwritten."""

    def __init__(self, directory: Path) -> None:
        self._directory = directory.resolve()
        for parent in (self._directory, *self._directory.parents):
            if (parent / ".git").exists():
                inside = self._directory.relative_to(parent).parts
                if not inside or inside[0] not in _IGNORED:
                    raise OcError(
                        R.RECOVERY_STATE_UNSAFE, "private reports cannot be kept in a checkout"
                    )
                break
        self._directory.mkdir(mode=0o700, parents=True, exist_ok=True)

    @contextmanager
    def lock(self) -> Iterator[None]:
        """One dry run at a time, so two cannot propose the same candidate."""
        handle = os.open(self._directory / ".lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield
        finally:
            os.close(handle)

    def reports(self) -> list[dict[str, Any]]:
        found = []
        for path in sorted(self._directory.glob("*.json")):
            report = load_file(path)
            if f"sha256:{path.stem}" != report_digest(report):
                raise OcError(R.RECOVERY_STATE_DAMAGED, "a stored report was changed")
            check_report(report)
            found.append(report)
        return found

    def save(self, report: Mapping[str, Any]) -> None:
        """All of the report or none of it, even if the process stops here."""
        target = self._directory / (report_digest(report).removeprefix("sha256:") + ".json")
        handle, name = tempfile.mkstemp(prefix=".partial-", dir=self._directory)
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                stream.write(pretty(dict(report)))
                stream.flush()
                os.fsync(stream.fileno())
            Path(name).replace(target)
        except BaseException:
            Path(name).unlink(missing_ok=True)
            raise
