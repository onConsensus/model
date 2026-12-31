"""Connect a worker request to a task and source-rights decisions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from oc.core.contracts import Task
from oc.core.errors import OcError
from oc.core.interfaces import Action, RightsEvaluator, RightsResult
from oc.sandbox.reasons import SandboxReason as R

if TYPE_CHECKING:
    from oc.sandbox.jobs import Job


@dataclass(frozen=True, slots=True)
class TaskAuthority:
    """A trusted caller's task and authenticated role, plus the active evaluator.

    The launcher cannot authenticate a person. The caller supplies the role
    and, for proposals, the same writer identity used to acquire the lease.
    """

    task: Task
    rights: RightsEvaluator
    role: str
    writer: str | None = None

    def sources(self, job: Job, *, proposes: bool, at: str) -> dict[str, str]:
        task = self.task
        tool = "sandbox.propose" if proposes else "sandbox.test"
        if (
            job.task_digest != task.digest
            or job.actor_role != self.role
            or self.role != task.actor_role
            or job.as_of != task.as_of
            or tool not in task.requested_tools
            or task.budget.max_tool_calls < 1
            or job.limits.wall_ms > task.budget.max_wall_ms
            or (proposes and (self.writer is None or self.writer != job.writer))
        ):
            raise OcError(R.SANDBOX_TASK_NOT_AUTHORIZED, "job is outside the task's authority")
        allowed: dict[str, str] = {}
        for ref in task.source_refs:
            if (
                ref.project != task.project
                or ref.repository != job.repository
                or ref.revision != job.base_revision
                or ref.path in allowed
            ):
                raise OcError(R.SANDBOX_SOURCE_NOT_AUTHORIZED, "source is outside the job snapshot")
            # This worker stores eligible local streams and artifact bytes.
            for action in (Action.RETRIEVE_LOCAL, Action.STORE):
                decision = self.rights.evaluate(
                    ref, None, action, self.role, at, task.policy_revision
                )
                if (
                    decision.result is not RightsResult.ALLOW
                    or decision.policy_revision != task.policy_revision
                    or (decision.expires is not None and decision.expires <= at)
                ):
                    raise OcError(R.SANDBOX_SOURCE_NOT_AUTHORIZED, "source rights are not current")
            allowed[ref.path] = ref.digest
        if not allowed:
            raise OcError(R.SANDBOX_SOURCE_NOT_AUTHORIZED, "the task has no authorized sources")
        return allowed
