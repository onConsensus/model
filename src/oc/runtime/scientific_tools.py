"""Deterministic dispatch for explicitly admitted, public synthetic inputs."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from oc.consensus.membership import explain_change
from oc.core.canonical import canonical_bytes, digest_bytes, digest_object
from oc.core.contracts import SCHEMA_VERSION, Task
from oc.core.errors import OcError
from oc.core.extensions import known_tools
from oc.core.schema import validate
from oc.formal.expressions import evaluate_case
from oc.runtime.reasons import RuntimeReason as R
from oc.runtime.streaming import ToolProposal, ToolScope
from oc.systems.tally import count

_MAX_BATCH = 16
_MAX_ARGUMENT_BYTES = 16 * 1024
_MAX_RESULT_BYTES = 128 * 1024


def _membership(data: dict[str, Any]) -> dict[str, Any]:
    return explain_change(data["before"], data["after"])


@dataclass(frozen=True, slots=True)
class _Tool:
    schema: str
    run: Callable[[dict[str, Any]], dict[str, Any]]


_TOOLS: Mapping[str, _Tool] = MappingProxyType(
    {
        "formal.evaluate": _Tool("v1/formal/math_case.schema.json", evaluate_case),
        "consensus.change": _Tool("v1/runtime/public_quorum_case.schema.json", _membership),
        "systems.count": _Tool("v1/systems/decision_case.schema.json", count),
    }
)


@dataclass(frozen=True, slots=True)
class PublicToolPolicy:
    """Trusted dispatcher inputs bound to a single task and known public cases."""

    task_digest: str
    implementation_revision: str
    approved_calls: frozenset[tuple[str, str]]

    def scope(self, task: Task) -> ToolScope:
        if self.task_digest != task.digest or any(
            source.sensitivity != "public" for source in task.source_refs
        ):
            raise OcError(R.RUNTIME_TOOL_BLOCKED, "public tools require an exact public task")
        validate(self.implementation_revision, "v1/runtime/tool_revision.schema.json")
        allowed = {name for name, _ in self.approved_calls} & set(task.requested_tools)
        catalog = known_tools()
        selected = {
            name: catalog[name]
            for name in sorted(allowed & _TOOLS.keys())
            if name in catalog and catalog[name].effect == "read"
        }
        return ToolScope(task, selected, {name: _TOOLS[name].schema for name in selected})


def _decode(
    scope: ToolScope, policy: PublicToolPolicy, proposal: ToolProposal
) -> tuple[_Tool, dict[str, Any], str]:
    if proposal.name not in scope.tools or len(proposal.arguments) > _MAX_ARGUMENT_BYTES:
        raise OcError(R.RUNTIME_TOOL_BLOCKED, "the proposed tool is outside the public task scope")
    arguments = proposal.decode_arguments()
    if not isinstance(arguments, dict) or canonical_bytes(arguments) != proposal.arguments:
        raise OcError(R.RUNTIME_TOOL_BLOCKED, "the proposed arguments are not a canonical object")
    digest = digest_bytes(proposal.arguments)
    if (proposal.name, digest) not in policy.approved_calls:
        raise OcError(R.RUNTIME_TOOL_BLOCKED, "the exact inputs have no independent admission")
    tool = _TOOLS[proposal.name]
    validate(arguments, tool.schema)
    if proposal.name == "formal.evaluate" and arguments["max_operations"] > 10_000:
        raise OcError(
            R.RUNTIME_TOOL_BLOCKED, "the exact expression exceeds the tool operation budget"
        )
    return tool, arguments, digest


def dispatch_public_tools(
    task: Task, policy: PublicToolPolicy, proposals: Sequence[ToolProposal]
) -> tuple[dict[str, Any], ...]:
    """Run one bounded public batch and bind each result to exact inputs."""
    scope = policy.scope(task)
    if len(proposals) > min(_MAX_BATCH, task.budget.max_tool_calls):
        raise OcError(R.RUNTIME_TOOL_BLOCKED, "the tool-call budget was exceeded")
    deadline = time.monotonic() + task.budget.max_wall_ms / 1000
    decoded = [_decode(scope, policy, proposal) for proposal in proposals]
    receipts = []
    for position, (proposal, (tool, arguments, arguments_digest)) in enumerate(
        zip(proposals, decoded, strict=True)
    ):
        if time.monotonic() >= deadline:
            raise OcError(R.RUNTIME_TOOL_DEADLINE, "the public-tool deadline elapsed")
        try:
            result = tool.run(arguments)
        except OcError as error:
            raise OcError(error.code, "the public deterministic tool refused the case") from None
        if time.monotonic() >= deadline:
            raise OcError(R.RUNTIME_TOOL_DEADLINE, "the public-tool deadline elapsed")
        result_bytes = canonical_bytes(result)
        if len(result_bytes) > _MAX_RESULT_BYTES:
            raise OcError(R.RUNTIME_TOOL_BLOCKED, "the deterministic result exceeds its byte limit")
        body = {
            "schema_version": SCHEMA_VERSION,
            "task_digest": task.digest,
            "implementation_revision": policy.implementation_revision,
            "position": position,
            "tool": proposal.name,
            "argument_digest": arguments_digest,
            "result_digest": digest_bytes(result_bytes),
            "result": result,
            "basis": "SYNTHETIC_TOOL_RESULT",
        }
        receipt = body | {"receipt_digest": digest_object("runtime.public_tool_result", body)}
        validate(receipt, "v1/runtime/public_tool_receipt.schema.json")
        receipts.append(receipt)
    return tuple(receipts)


def verify_public_tools(
    task: Task, policy: PublicToolPolicy, proposals: Sequence[ToolProposal], claimed: Any
) -> bool:
    """Replay the approved batch to check a model's claimed receipts."""
    if not isinstance(claimed, list) or len(claimed) != len(proposals):
        return False
    for item in claimed:
        validate(item, "v1/runtime/public_tool_receipt.schema.json")
    return canonical_bytes(claimed) == canonical_bytes(
        list(dispatch_public_tools(task, policy, proposals))
    )
