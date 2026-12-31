"""Run one job in a disposable worker and account for everything it did."""

from __future__ import annotations

import datetime as dt
import os
import re
import tempfile
import threading
import unicodedata
from collections.abc import Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from oc.core.canonical import digest_bytes, digest_object, loads, pretty
from oc.core.contracts import SCHEMA_VERSION, check_version, parse_time
from oc.core.errors import OcError
from oc.core.paths import MAX_SOURCE_BYTES, read_verified, safe_relpath
from oc.core.schema import validate
from oc.sandbox.authority import TaskAuthority
from oc.sandbox.boundary import Layout, stage_source, tree_digest
from oc.sandbox.commands import CommandPolicy, Origin
from oc.sandbox.leases import Lease, LeaseStore
from oc.sandbox.proposals import build_proposal
from oc.sandbox.reasons import SandboxReason as R
from oc.sandbox.workers import (
    GUARANTEES,
    Ended,
    Limits,
    NamespaceBackend,
    WorkerBackend,
    WorkerResult,
    require_isolation,
)

PROPOSED = "proposed/"
_MAX_OUTPUTS = 4096
_SHA256 = re.compile(r"sha256:[0-9a-f]{64}")
_CONTRACT = "v1/sandbox/{}.schema.json"


@dataclass(frozen=True, slots=True)
class Job:
    job_id: str
    task_digest: str
    as_of: str
    actor_role: str
    repository: str
    base_revision: str
    source_digest: str
    command_id: str
    parameters: Mapping[str, str]
    expected_outputs: tuple[str, ...]
    protected: tuple[str, ...]
    lease_token: int | None
    writer: str | None
    limits: Limits
    digest: str

    @classmethod
    def from_dict(cls, data: Any) -> Job:
        check_version(data)
        validate(data, _CONTRACT.format("job"))
        parse_time(data["as_of"], "/as_of")
        lease = data["lease"] or {"token": None, "writer": None}
        return cls(
            job_id=data["job_id"],
            task_digest=data["task_digest"],
            as_of=data["as_of"],
            actor_role=data["actor_role"],
            repository=data["repository"],
            base_revision=data["base_revision"],
            source_digest=data["source_digest"],
            command_id=data["command"]["id"],
            parameters=dict(data["command"]["parameters"]),
            expected_outputs=tuple(data["expected_outputs"]),
            protected=tuple(data["protected"]),
            lease_token=lease["token"],
            writer=lease["writer"],
            limits=Limits(**data["limits"]),
            digest=digest_object("job", data),
        )


def store_artifact(directory: Path, data: bytes) -> str:
    """Write bytes under their own digest, read them back and return the digest."""
    digest = digest_bytes(data)
    name = digest.removeprefix("sha256:")
    temporary: Path | None = None
    try:
        try:
            with tempfile.NamedTemporaryFile(dir=directory, delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(temporary, directory / name)
            except FileExistsError:
                # A digest identifies immutable bytes. Check an existing object in place.
                pass
            fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    except OSError:
        raise OcError(R.SANDBOX_ARTIFACT_INVALID, "the artifact could not be stored") from None
    read_artifact(directory, digest)
    return digest


def read_artifact(directory: Path, digest: str) -> bytes:
    """Stored bytes, checked against the digest that names them."""
    if not _SHA256.fullmatch(digest):
        raise OcError(R.SANDBOX_ARTIFACT_INVALID, "expected an artifact digest")
    try:
        return read_verified(directory, digest.removeprefix("sha256:"), digest)
    except OcError as error:
        raise OcError(R.SANDBOX_ARTIFACT_INVALID, error.detail) from None


def _check_lease(
    job: Job, leases: LeaseStore | None, now: str, authority: TaskAuthority | None
) -> Lease:
    if job.lease_token is None or job.writer is None or leases is None:
        raise OcError(R.SANDBOX_LEASE_INVALID, "a proposal needs a lease")
    lease = leases.verify(
        job.lease_token, writer=job.writer, base_revision=job.base_revision, now=now
    )
    if (
        lease.repository != job.repository
        or lease.task_digest != job.task_digest
        or (authority is not None and lease.task_id != authority.task.task_id)
    ):
        raise OcError(R.SANDBOX_LEASE_INVALID, "the lease is for another repository or task")
    return lease


def _check_outputs(job: Job, result: WorkerResult, proposes: bool) -> dict[str, bytes]:
    """The declared outputs, or an error if there is one more or one fewer."""
    if result.special:
        raise OcError(R.SANDBOX_OUTPUT_UNEXPECTED, "an output is a link or special file")
    outputs = dict(result.files)
    if len(outputs) > _MAX_OUTPUTS:
        raise OcError(R.SANDBOX_OUTPUT_LIMIT, "too many output files")
    declared = set(job.expected_outputs)
    aliases: set[str] = set()
    for path in outputs:
        try:
            safe_relpath(path)
        except OcError:
            raise OcError(R.SANDBOX_OUTPUT_UNEXPECTED, "an output has an unsafe name") from None
        name = unicodedata.normalize("NFC", path).casefold()
        if name in aliases:
            raise OcError(R.SANDBOX_OUTPUT_UNEXPECTED, "output names are ambiguous")
        aliases.add(name)
        if path not in declared and not (proposes and path.startswith(PROPOSED)):
            raise OcError(R.SANDBOX_OUTPUT_UNEXPECTED, "an output was not declared")
    if declared - outputs.keys():
        raise OcError(R.SANDBOX_OUTPUT_MISSING, "a declared output is missing")
    return outputs


def _utc_now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def run_job(
    data: Any,
    *,
    layout: Layout,
    policy: CommandPolicy,
    backend: WorkerBackend,
    leases: LeaseStore | None = None,
    now: Sequence[str] = (),
    cancel: threading.Event | None = None,
    origin: Origin = Origin.TASK,
    authority: TaskAuthority | None = None,
) -> dict[str, Any]:
    """Run a job and return its receipt.

    An OcError means that nothing ran. Once a worker has started, the outcome is
    always a receipt, and outputs are stored only if the status is COMPLETED.

    The optional trusted `now` values provide deterministic replay of lease
    and rights checks. Otherwise the host clock is read at each checkpoint.
    `authority` checks the task and policy for a staged source snapshot. A
    trusted caller that omits it is responsible for making that authorization.
    """
    job = Job.from_dict(data)
    before = now[0] if now else _utc_now()
    command = policy.authorize(job.command_id, job.parameters, role=job.actor_role, origin=origin)
    lease = _check_lease(job, leases, before, authority) if command.proposes else None
    allowed = authority.sources(job, proposes=command.proposes, at=before) if authority else None
    for path in job.expected_outputs:
        safe_relpath(path)
        if path.startswith(PROPOSED) and not command.proposes:
            raise OcError(R.SANDBOX_OUTPUT_UNEXPECTED, "a read-only job cannot declare a proposal")
    if isinstance(backend, NamespaceBackend):
        backend.check_private_roots((layout.source, layout.scratch, layout.artifacts, layout.state))
    guarantees = require_isolation(backend)
    if allowed is None and tree_digest(layout.source) != job.source_digest:
        raise OcError(R.SANDBOX_SOURCE_CHANGED, "the source is not the tree the job names")
    if authority is not None:
        authority.sources(job, proposes=command.proposes, at=now[0] if now else _utc_now())
    snapshot = (
        stage_source(layout, allowed, job.source_digest)
        if allowed is not None
        else (nullcontext(layout.source))
    )
    stop = cancel if cancel is not None else threading.Event()
    with snapshot as source:
        current = now[0] if now else _utc_now()
        if lease is not None:
            _check_lease(job, leases, current, authority)
        if authority is not None:
            authority.sources(job, proposes=command.proposes, at=current)
        result = (
            WorkerResult(Ended.CANCELLED, None, b"", b"", {}, (), True, 0)
            if stop.is_set()
            else backend.run(command.argv, source, job.limits, stop)
        )

    after = now[-1] if now else _utc_now()
    source_error: str | None = None
    if authority is not None:
        try:
            authority.sources(job, proposes=command.proposes, at=after)
        except OcError as error:
            source_error = error.code.value
    unchanged = False
    if source_error is None:
        try:
            unchanged = tree_digest(layout.source, allowed=allowed) == job.source_digest
        except (OcError, OSError):
            pass
    codes: list[str] = []
    artifacts: list[dict[str, Any]] = []
    proposal_digest: str | None = None
    if result.ended is Ended.TIMED_OUT:
        status, codes = "TIMED_OUT", [R.SANDBOX_TIMEOUT.value]
    elif result.ended is Ended.CANCELLED or stop.is_set():
        status, codes = "CANCELLED", [R.SANDBOX_CANCELLED.value]
    elif result.ended is Ended.OUTPUT_LIMIT:
        status, codes = "REJECTED", [R.SANDBOX_OUTPUT_LIMIT.value]
    elif result.ended is Ended.CRASHED:
        status, codes = "REJECTED", [R.SANDBOX_WORKER_FAILED.value]
    elif result.exit_code != 0:
        status, codes = "FAILED", [R.SANDBOX_COMMAND_FAILED.value]
    else:
        status = "COMPLETED"
    if not unchanged:
        status = "REJECTED"
        codes.append(source_error or R.SANDBOX_SOURCE_CHANGED.value)
    if not result.torn_down:
        status = "REJECTED"
        codes.append(R.SANDBOX_CLEANUP_FAILED.value)

    output_size = len(result.stdout) + len(result.stderr) + sum(map(len, result.files.values()))
    bounded = output_size <= job.limits.output_bytes and all(
        len(data) <= MAX_SOURCE_BYTES
        for data in (result.stdout, result.stderr, *result.files.values())
    )
    if not bounded:
        status = "REJECTED"
        codes.append(R.SANDBOX_OUTPUT_LIMIT.value)
    if status == "COMPLETED":
        try:
            outputs = _check_outputs(job, result, command.proposes)
            if authority is not None:
                authority.sources(job, proposes=command.proposes, at=now[-1] if now else _utc_now())
            if lease is not None:
                # The run took time. The lease must still be ours when we accept.
                lease = _check_lease(job, leases, after, authority)
                proposal = build_proposal(
                    layout.source,
                    job.base_revision,
                    {
                        path.removeprefix(PROPOSED): content
                        for path, content in outputs.items()
                        if path.startswith(PROPOSED)
                    },
                    scope=lease.scope,
                    protected=job.protected,
                    max_diff_bytes=job.limits.output_bytes - output_size,
                ).to_dict()
                if allowed is not None and any(
                    item["before"] != allowed.get(item["path"]) for item in proposal["files"]
                ):
                    raise OcError(R.SANDBOX_SOURCE_CHANGED, "proposal base differs from snapshot")
                proposal_bytes = pretty(proposal).encode()
                if len(proposal_bytes) > min(
                    MAX_SOURCE_BYTES, job.limits.output_bytes - output_size
                ):
                    raise OcError(R.SANDBOX_OUTPUT_LIMIT, "proposal and outputs exceed their limit")
                _check_lease(job, leases, now[-1] if now else _utc_now(), authority)
                proposal_digest = store_artifact(layout.artifacts, proposal_bytes)
            for path in sorted(outputs):
                artifacts.append(
                    {
                        "path": path,
                        "digest": store_artifact(layout.artifacts, outputs[path]),
                        "size": len(outputs[path]),
                    }
                )
        except OcError as error:
            status, codes = "REJECTED", [str(error.code)]
            artifacts, proposal_digest = [], None

    stdout_digest, stderr_digest = None, None
    if status in ("COMPLETED", "FAILED") and result.ended is Ended.EXITED and bounded:
        # Program output may quote the source, so it stays in local state and the
        # receipt names it by digest only.
        try:
            if authority is not None:
                authority.sources(job, proposes=command.proposes, at=now[-1] if now else _utc_now())
            stdout_digest = store_artifact(layout.state, result.stdout)
            stderr_digest = store_artifact(layout.state, result.stderr)
        except OcError as error:
            status = "REJECTED"
            codes.append(error.code.value)
            stdout_digest, stderr_digest = None, None
            artifacts, proposal_digest = [], None
    body = {
        "schema_version": SCHEMA_VERSION,
        "job_id": job.job_id,
        "job_digest": job.digest,
        "task_digest": job.task_digest,
        "as_of": job.as_of,
        "base_revision": job.base_revision,
        "source_digest": job.source_digest,
        "command_id": command.command_id,
        "status": status,
        "exit_code": result.exit_code,
        "reason_codes": sorted(set(codes)),
        "backend": backend.id,
        "guarantees": sorted(guarantees),
        "limits": job.limits.to_dict(),
        "stdout_digest": stdout_digest,
        "stderr_digest": stderr_digest,
        "artifacts": artifacts,
        "proposal_digest": proposal_digest,
        "cleanup": {
            "processes_gone": result.torn_down,
            "source_unchanged": unchanged,
            "storage": "memory",
        },
    }
    receipt = body | {"receipt_digest": digest_object("worker_receipt", body)}
    validate(receipt, _CONTRACT.format("worker_receipt"))
    return receipt


def check_receipt(data: Any) -> None:
    """Verify a stored worker receipt's schema and digest."""
    check_version(data)
    validate(data, _CONTRACT.format("worker_receipt"))
    body = {key: value for key, value in data.items() if key != "receipt_digest"}
    if digest_object("worker_receipt", body) != data["receipt_digest"]:
        raise OcError(R.SANDBOX_ARTIFACT_INVALID, "the receipt was changed")
    complete = data["status"] == "COMPLETED"
    if (
        (
            complete
            and (
                data["exit_code"] != 0
                or data["reason_codes"]
                or not GUARANTEES <= set(data["guarantees"])
                or not data["cleanup"]["processes_gone"]
                or not data["cleanup"]["source_unchanged"]
            )
        )
        or (not complete and (data["artifacts"] or data["proposal_digest"] is not None))
        or len({item["path"] for item in data["artifacts"]}) != len(data["artifacts"])
    ):
        raise OcError(R.SANDBOX_ARTIFACT_INVALID, "the receipt is inconsistent")
    for item in data["artifacts"]:
        try:
            safe_relpath(item["path"])
        except OcError:
            raise OcError(R.SANDBOX_ARTIFACT_INVALID, "unsafe artifact path in receipt") from None


class ReviewerView:
    """Everything a reviewer may do with a job: read. There is no method that writes.

    A reviewer who wants to run a check submits a job with their own role, which
    `CommandPolicy` limits to commands that do not propose changes.
    """

    def __init__(self, layout: Layout, receipt: Any) -> None:
        check_receipt(receipt)
        self._artifacts = layout.artifacts
        self._receipt = loads(pretty(receipt).encode())

    @property
    def status(self) -> str:
        return str(self._receipt["status"])

    def artifact(self, path: str) -> bytes:
        for item in self._receipt["artifacts"]:
            if item["path"] == path:
                data = read_artifact(self._artifacts, item["digest"])
                if len(data) != item["size"]:
                    raise OcError(R.SANDBOX_ARTIFACT_INVALID, "artifact size differs from receipt")
                return data
        raise OcError(R.SANDBOX_ARTIFACT_INVALID, "the receipt lists no such artifact")

    def proposal(self) -> bytes | None:
        digest = self._receipt["proposal_digest"]
        return None if digest is None else read_artifact(self._artifacts, digest)
