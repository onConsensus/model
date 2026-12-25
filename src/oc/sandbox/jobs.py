"""Run one job in a disposable worker and account for everything it did."""

from __future__ import annotations

import os
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from oc.core.canonical import digest_bytes, digest_object, pretty
from oc.core.contracts import SCHEMA_VERSION, check_version, parse_time
from oc.core.errors import OcError
from oc.core.paths import read_verified, safe_relpath
from oc.core.schema import validate
from oc.sandbox.boundary import Layout, tree_digest
from oc.sandbox.commands import CommandPolicy, Origin
from oc.sandbox.leases import Lease, LeaseStore
from oc.sandbox.proposals import build_proposal
from oc.sandbox.reasons import SandboxReason as R
from oc.sandbox.workers import Ended, Limits, WorkerBackend, WorkerResult, require_isolation

PROPOSED = "proposed/"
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
            parameters=data["command"]["parameters"],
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
    temporary = directory / f".{name}.{os.getpid()}.{threading.get_ident()}"
    try:
        with temporary.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(directory / name)
    finally:
        temporary.unlink(missing_ok=True)
    read_artifact(directory, digest)
    return digest


def read_artifact(directory: Path, digest: str) -> bytes:
    """Stored bytes, checked against the digest that names them."""
    try:
        return read_verified(directory, digest.removeprefix("sha256:"), digest)
    except OcError as error:
        raise OcError(R.SANDBOX_ARTIFACT_INVALID, error.detail) from None


def _check_lease(job: Job, leases: LeaseStore | None, now: str) -> Lease:
    if job.lease_token is None or job.writer is None or leases is None:
        raise OcError(R.SANDBOX_LEASE_INVALID, "a proposal needs a lease")
    lease = leases.verify(
        job.lease_token, writer=job.writer, base_revision=job.base_revision, now=now
    )
    if lease.repository != job.repository:
        raise OcError(R.SANDBOX_LEASE_INVALID, "the lease is for another repository")
    return lease


def _check_outputs(job: Job, result: WorkerResult, proposes: bool) -> dict[str, bytes]:
    """The declared outputs, or an error if there is one more or one fewer."""
    if result.special:
        raise OcError(R.SANDBOX_OUTPUT_UNEXPECTED, "an output is a link or special file")
    outputs = dict(result.files)
    declared = set(job.expected_outputs)
    for path in outputs:
        try:
            safe_relpath(path)
        except OcError:
            raise OcError(R.SANDBOX_OUTPUT_UNEXPECTED, "an output has an unsafe name") from None
        if path not in declared and not (proposes and path.startswith(PROPOSED)):
            raise OcError(R.SANDBOX_OUTPUT_UNEXPECTED, "an output was not declared")
    if declared - outputs.keys():
        raise OcError(R.SANDBOX_OUTPUT_MISSING, "a declared output is missing")
    return outputs


def run_job(
    data: Any,
    *,
    layout: Layout,
    policy: CommandPolicy,
    backend: WorkerBackend,
    leases: LeaseStore | None = None,
    now: Sequence[str] = (),
    cancel: threading.Event | None = None,
) -> dict[str, Any]:
    """Run a job and return its receipt.

    An OcError means that nothing ran. Once a worker has started, the outcome is
    always a receipt, and outputs are stored only if the status is COMPLETED.

    `now` is the time before and after the run, used to check the lease. It
    defaults to the job's `as_of`; a caller with real leases passes real times.
    """
    job = Job.from_dict(data)
    before, after = (now[0], now[-1]) if now else (job.as_of, job.as_of)
    command = policy.authorize(
        job.command_id, job.parameters, role=job.actor_role, origin=Origin.TASK
    )
    lease = _check_lease(job, leases, before) if command.proposes else None
    guarantees = require_isolation(backend)
    if tree_digest(layout.source) != job.source_digest:
        raise OcError(R.SANDBOX_SOURCE_CHANGED, "the source is not the tree the job names")

    result = backend.run(command.argv, layout.source, job.limits, cancel or threading.Event())

    unchanged = tree_digest(layout.source) == job.source_digest
    codes: list[str] = []
    artifacts: list[dict[str, Any]] = []
    proposal_digest: str | None = None
    if result.ended is Ended.TIMED_OUT:
        status, codes = "TIMED_OUT", [R.SANDBOX_TIMEOUT.value]
    elif result.ended is Ended.CANCELLED:
        status, codes = "CANCELLED", [R.SANDBOX_CANCELLED.value]
    elif result.ended is Ended.CRASHED:
        status, codes = "REJECTED", [R.SANDBOX_WORKER_FAILED.value]
    elif result.exit_code != 0:
        status, codes = "FAILED", [R.SANDBOX_COMMAND_FAILED.value]
    else:
        status = "COMPLETED"
    if not unchanged:
        status = "REJECTED"
        codes.append(R.SANDBOX_SOURCE_CHANGED.value)
    if not result.torn_down:
        status = "REJECTED"
        codes.append(R.SANDBOX_CLEANUP_FAILED.value)

    if status == "COMPLETED":
        try:
            outputs = _check_outputs(job, result, command.proposes)
            if lease is not None:
                # The run took time. The lease must still be ours when we accept.
                lease = _check_lease(job, leases, after)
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
                ).to_dict()
                proposal_digest = store_artifact(layout.artifacts, pretty(proposal).encode())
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

    exited = result.ended is Ended.EXITED
    if exited:
        # Program output may quote the source, so it stays in local state and the
        # receipt names it by digest only.
        store_artifact(layout.state, result.stdout)
        store_artifact(layout.state, result.stderr)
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
        "reason_codes": sorted(codes),
        "backend": backend.id,
        "guarantees": sorted(guarantees),
        "limits": job.limits.to_dict(),
        "stdout_digest": digest_bytes(result.stdout) if exited else None,
        "stderr_digest": digest_bytes(result.stderr) if exited else None,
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


class ReviewerView:
    """Everything a reviewer may do with a job: read. There is no method that writes.

    A reviewer who wants to run a check submits a job with their own role, which
    `CommandPolicy` limits to commands that do not propose changes.
    """

    def __init__(self, layout: Layout, receipt: Any) -> None:
        check_receipt(receipt)
        self._artifacts = layout.artifacts
        self._receipt = receipt

    @property
    def status(self) -> str:
        return str(self._receipt["status"])

    def artifact(self, path: str) -> bytes:
        for item in self._receipt["artifacts"]:
            if item["path"] == path:
                return read_artifact(self._artifacts, item["digest"])
        raise OcError(R.SANDBOX_ARTIFACT_INVALID, "the receipt lists no such artifact")

    def proposal(self) -> bytes | None:
        digest = self._receipt["proposal_digest"]
        return None if digest is None else read_artifact(self._artifacts, digest)
