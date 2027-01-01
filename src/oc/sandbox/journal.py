"""Private, local worker receipts and interrupted-job discovery."""

from __future__ import annotations

import os
import re
import stat
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Any

from oc.core.canonical import loads, pretty
from oc.core.contracts import SCHEMA_VERSION
from oc.core.errors import OcError, Reason
from oc.core.paths import read_below
from oc.sandbox.jobs import Job, check_receipt
from oc.sandbox.reasons import SandboxReason as R

_JOB_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,127}")
_REASON = re.compile(r"[A-Z][A-Z_0-9]{0,127}")


class JobJournal:
    """Hold a local lock while a job runs. Never revive an interrupted job ID.

    The state directory belongs to the controller and is not mounted in the
    worker. A stale record commits only to which job was attempted.
    """

    def __init__(self, state: Path) -> None:
        self._state = state
        self._root = state / "jobs"

    def _record(self, job_id: str) -> dict[str, Any]:
        if not _JOB_ID.fullmatch(job_id):
            raise OcError(R.SANDBOX_JOB_STATE, "not a job identifier")
        try:
            record = loads(read_below(self._state, f"jobs/{job_id}.json"))
        except OcError as error:
            if error.code is Reason.SOURCE_MISSING:
                return {}
            raise OcError(R.SANDBOX_JOB_STATE, "unreadable job record") from None
        if (
            not isinstance(record, dict)
            or record.get("job_id") != job_id
            or record.get("schema_version") != SCHEMA_VERSION
            or not isinstance(record.get("job_digest"), str)
            or "receipt" not in record
        ):
            raise OcError(R.SANDBOX_JOB_STATE, "invalid job record")
        receipt, refusal = record["receipt"], record.get("refusal")
        if refusal is not None and (
            receipt is not None or not isinstance(refusal, str) or not _REASON.fullmatch(refusal)
        ):
            raise OcError(R.SANDBOX_JOB_STATE, "invalid job refusal")
        if receipt is not None:
            check_receipt(receipt)
            if (receipt["job_id"], receipt["job_digest"]) != (job_id, record["job_digest"]):
                raise OcError(R.SANDBOX_JOB_STATE, "receipt belongs to another job")
        return record

    @contextmanager
    def _locked(self, job_id: str, *, write: bool = True) -> Iterator[IO[bytes] | None]:
        if not _JOB_ID.fullmatch(job_id):
            raise OcError(R.SANDBOX_JOB_STATE, "not a job identifier")
        try:
            import fcntl
        except ImportError:
            raise OcError(R.SANDBOX_ISOLATION_UNAVAILABLE, "job locks need Linux") from None
        try:
            if write:
                self._root.mkdir(mode=0o700, exist_ok=True)
            directory = os.open(self._root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fd = os.open(
                    f"{job_id}.lock",
                    (os.O_CREAT | os.O_RDWR if write else os.O_RDONLY)
                    | os.O_NOFOLLOW
                    | os.O_NONBLOCK,
                    0o600,
                    dir_fd=directory,
                )
            finally:
                os.close(directory)
        except OSError:
            raise OcError(R.SANDBOX_JOB_STATE, "cannot open the private job lock") from None
        with os.fdopen(fd, "r+b" if write else "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise OcError(R.SANDBOX_JOB_STATE, "job lock is not a regular file")
            try:
                mode = fcntl.LOCK_EX if write else fcntl.LOCK_SH
                fcntl.flock(handle, mode | fcntl.LOCK_NB)
            except BlockingIOError:
                yield None
                return
            except OSError:
                raise OcError(R.SANDBOX_JOB_STATE, "cannot acquire the private job lock") from None
            yield handle

    def _write(
        self,
        job: Job,
        receipt: dict[str, Any] | None,
        *,
        refusal: str | None = None,
    ) -> None:
        record = {
            "schema_version": SCHEMA_VERSION,
            "job_id": job.job_id,
            "job_digest": job.digest,
            "receipt": receipt,
        }
        if refusal is not None:
            record["refusal"] = refusal
        temporary: Path | None = None
        try:
            try:
                with tempfile.NamedTemporaryFile(dir=self._root, delete=False) as stream:
                    temporary = Path(stream.name)
                    stream.write(pretty(record).encode())
                    stream.flush()
                    os.fsync(stream.fileno())
                temporary.replace(self._root / f"{job.job_id}.json")
                fd = os.open(self._root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
        except OSError:
            raise OcError(R.SANDBOX_JOB_STATE, "cannot persist the private job record") from None

    def execute(self, job: Job, launch: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        with self._locked(job.job_id) as lock:
            if lock is None:
                raise OcError(R.SANDBOX_JOB_STATE, "a controller is already running this job")
            if self._record(job.job_id):
                raise OcError(R.SANDBOX_JOB_STATE, "this job ID has already been used")
            self._write(job, None)
            try:
                receipt = launch()
            except OcError as error:
                # The worker contract reserves these errors for refusals before dispatch.
                self._write(job, None, refusal=error.code.value)
                raise
            check_receipt(receipt)
            if (receipt["job_id"], receipt["job_digest"]) != (job.job_id, job.digest):
                raise OcError(R.SANDBOX_JOB_STATE, "receipt belongs to another job")
            self._write(job, receipt)
            return receipt

    def status(self, job_id: str) -> dict[str, Any]:
        """Distinguish a live controller from an unattended, incomplete run."""
        record = self._record(job_id)
        if not record:
            return {"job_id": job_id, "status": "NOT_FOUND", "receipt": None}
        with self._locked(job_id, write=False) as lock:
            record = self._record(job_id)
            receipt = record.get("receipt")
            refusal = record.get("refusal")
            if lock is None:
                state = "RUNNING"
            elif receipt is not None:
                state = receipt["status"]
            elif refusal is not None:
                return {
                    "job_id": job_id,
                    "status": "REFUSED",
                    "receipt": None,
                    "reason_code": refusal,
                }
            else:
                state = "INTERRUPTED"
            return {"job_id": job_id, "status": state, "receipt": receipt}
