"""`oc sandbox`."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, REFUSED, emit
from oc.core.contracts import Task
from oc.core.errors import OcError
from oc.core.extensions import Command, known_tools
from oc.core.interfaces import RightsEvaluator
from oc.core.offline import SnapshotPolicy
from oc.review.ledger import ReviewLedger
from oc.rights.policy import RightsPolicy
from oc.sandbox.authority import TaskAuthority
from oc.sandbox.boundary import Layout, tree_digest
from oc.sandbox.commands import CommandPolicy, CommandSpec, Origin
from oc.sandbox.jobs import Job, run_job
from oc.sandbox.journal import JobJournal
from oc.sandbox.reasons import SandboxReason as R
from oc.sandbox.workers import GUARANTEES, NamespaceBackend

PYTHON = os.path.realpath(sys.executable)

# The commands `oc sandbox run` offers. All of them only test. Add one here in a
# reviewed change; a task, a document or a model cannot.
DEFAULT_POLICY = CommandPolicy(
    [
        CommandSpec(
            "python.unittest",
            (PYTHON, "-m", "unittest", "discover", "-s", "{tests}"),
            {"tests": "path"},
        ),
    ]
)


def _configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("probe", help="test this machine's isolation from inside a worker")
    digest = actions.add_parser("tree-digest", help="digest of a source directory")
    digest.add_argument("directory", type=Path)
    run = actions.add_parser("run", help="run a test job in a disposable worker")
    run.add_argument("job", type=Path)
    run.add_argument("--task", type=Path, required=True, help="authoritative core task document")
    run.add_argument("--policy", type=Path, required=True, help="current source-rights policy")
    run.add_argument("--reviews", type=Path, help="human decision ledger used by the policy")
    status = actions.add_parser("status", help="read a job receipt or report interruption")
    status.add_argument("job_id")
    status.add_argument("--state", type=Path, required=True)
    for name in ("source", "scratch", "artifacts", "state"):
        run.add_argument(f"--{name}", type=Path, required=True)


def _run(args: argparse.Namespace) -> int:
    if args.action == "tree-digest":
        emit({"digest": tree_digest(args.directory)})
        return OK
    if args.action == "status":
        report = JobJournal(args.state.absolute()).status(args.job_id)
        emit(report)
        if report["status"] == "REFUSED":
            return REFUSED
        return NO_DECISION if report["receipt"] is None else OK
    backend = NamespaceBackend()
    if args.action == "probe":
        try:
            shown, detail = backend.probe(), ""
        except OcError as error:
            shown, detail = frozenset(), error.detail
        missing = sorted(GUARANTEES - shown)
        emit({"backend": backend.id, "shown": sorted(shown), "missing": missing, "detail": detail})
        return REFUSED if missing else OK
    layout = Layout(
        *(getattr(args, name).absolute() for name in ("source", "scratch", "artifacts", "state"))
    )
    task = Task.from_dict(load_file(args.task), known_tools=known_tools())
    policy = load_file(args.policy)
    evaluator: RightsEvaluator
    if isinstance(policy, dict) and ("scopes" in policy or args.reviews):
        evaluator = RightsPolicy(
            policy, ReviewLedger(load_file(args.reviews)) if args.reviews else None
        )
    else:
        evaluator = SnapshotPolicy(policy)
    data = load_file(args.job)
    job = Job.from_dict(data)
    authority = TaskAuthority(task, evaluator, task.actor_role)
    # Reject independent of the job's asserted role before reserving its ID.
    command = DEFAULT_POLICY.authorize(
        job.command_id, job.parameters, role=task.actor_role, origin=Origin.TASK
    )
    if command.proposes:
        raise OcError(R.SANDBOX_REVIEWER_READ_ONLY, "the command line only runs checks")
    receipt = JobJournal(layout.state).execute(
        job,
        lambda: run_job(
            data, layout=layout, policy=DEFAULT_POLICY, backend=backend, authority=authority
        ),
    )
    emit(receipt)
    return OK if receipt["status"] == "COMPLETED" else REFUSED


COMMANDS = (Command("sandbox", "run checks in disposable workers", _configure, _run),)
