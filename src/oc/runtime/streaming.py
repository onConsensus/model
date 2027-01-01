"""An offline streaming contract with cooperative cancellation and read-only proposals."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from oc.core.canonical import canonical_bytes, loads
from oc.core.contracts import Task
from oc.core.errors import OcError
from oc.core.extensions import Tool
from oc.core.schema import validate
from oc.runtime.adapters import Capability, Fake, InferenceRequest, preflight
from oc.runtime.reasons import RuntimeReason as R

MAX_STREAM_BYTES = 1 << 20
MAX_EVENTS = 4096


@dataclass(frozen=True, slots=True)
class ToolScope:
    """Trusted dispatcher input. Valid proposals still need their own authorization."""

    task: Task
    tools: Mapping[str, Tool]
    argument_contracts: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class ToolProposal:
    name: str
    arguments: bytes = field(repr=False)

    def decode_arguments(self) -> dict[str, Any]:
        value: dict[str, Any] = loads(self.arguments)
        return value


@dataclass(frozen=True, slots=True)
class Started:
    session_id: str
    prompt_tokens: int


@dataclass(frozen=True, slots=True)
class Delta:
    session_id: str
    text: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class Proposed:
    session_id: str
    name: str
    arguments: dict[str, Any] = field(repr=False)


@dataclass(frozen=True, slots=True)
class Finished:
    session_id: str
    output_tokens: int
    reason: str = "stop"


Event = Started | Delta | Proposed | Finished


@dataclass(frozen=True, slots=True)
class StreamResult:
    text: str = field(repr=False)
    proposals: tuple[ToolProposal, ...] = ()
    output_tokens: int = 0


def _proposal(event: Proposed, scope: ToolScope | None, already: int) -> ToolProposal:
    tool = scope.tools.get(event.name) if scope else None
    if (
        scope is None
        or tool is None
        or tool.name != event.name
        or tool.effect != "read"
        or event.name not in scope.task.requested_tools
        or event.name not in scope.argument_contracts
        or already >= scope.task.budget.max_tool_calls
    ):
        raise OcError(R.RUNTIME_TOOL_BLOCKED, "the tool proposal falls outside the read-only scope")
    if not isinstance(event.arguments, dict):
        raise OcError(R.RUNTIME_RESPONSE_INVALID, "tool arguments must be an object")
    validate(event.arguments, scope.argument_contracts[event.name])
    return ToolProposal(event.name, canonical_bytes(event.arguments))


def _cancelled(cancel: Callable[[], bool]) -> None:
    if cancel():
        raise OcError(R.RUNTIME_CANCELLED, "the stream was cancelled")


def collect(
    events: Iterable[Event],
    *,
    session_id: str,
    prompt_tokens: int,
    output_limit: int,
    count_tokens: Callable[[str], int],
    cancel: Callable[[], bool],
    tools: ToolScope | None = None,
) -> StreamResult:
    """Keep content buffered until a matching terminal event validates the token count."""
    if (
        type(prompt_tokens) is not int
        or prompt_tokens < 0
        or type(output_limit) is not int
        or output_limit < 1
        or not session_id
    ):
        raise OcError(R.RUNTIME_STREAM_INVALID, "the stream limits or identity are invalid")
    text: list[str] = []
    proposals: list[ToolProposal] = []
    output: list[str] = []
    final = None
    size = 0
    started = False
    stream = iter(events)
    try:
        # Check before next() so a cancelled session does not consume another event.
        for index in range(MAX_EVENTS + 1):
            _cancelled(cancel)
            try:
                event = next(stream)
            except StopIteration:
                break
            if (
                index == MAX_EVENTS
                or final is not None
                or not isinstance(event, (Started, Delta, Proposed, Finished))
                or event.session_id != session_id
            ):
                raise OcError(R.RUNTIME_STREAM_INVALID, "invalid stream event or session binding")
            if index == 0:
                if not isinstance(event, Started) or type(event.prompt_tokens) is not int:
                    raise OcError(R.RUNTIME_STREAM_INVALID, "the stream needs a prompt receipt")
                if event.prompt_tokens != prompt_tokens:
                    raise OcError(R.RUNTIME_PROMPT_ALTERED, "the stream read a different prompt")
                started = True
                continue
            if isinstance(event, Finished):
                if event.reason != "stop":
                    raise OcError(R.RUNTIME_OUTPUT_INCOMPLETE, "the stream ended without a stop")
                if type(event.output_tokens) is not int:
                    raise OcError(R.RUNTIME_RESPONSE_INVALID, "the output usage is invalid")
                final = event.output_tokens
                continue
            if isinstance(event, Delta) and isinstance(event.text, str):
                piece = event.text
                text.append(piece)
            elif isinstance(event, Proposed):
                call = _proposal(event, tools, len(proposals))
                proposals.append(call)
                piece = canonical_bytes(
                    {"tool": call.name, "arguments": call.decode_arguments()}
                ).decode()
            else:
                raise OcError(R.RUNTIME_STREAM_INVALID, "unexpected stream event")
            size += len(piece.encode("utf-8"))
            if size > MAX_STREAM_BYTES:
                raise OcError(
                    R.RUNTIME_RESPONSE_INVALID, "the streamed response exceeds its byte limit"
                )
            output.append(piece)
        _cancelled(cancel)
        if not started or final is None:
            raise OcError(R.RUNTIME_OUTPUT_INCOMPLETE, "the stream ended before commit")
        counted = count_tokens("".join(output))
        if type(counted) is not int or counted != final or not 0 <= final <= output_limit:
            raise OcError(R.RUNTIME_RESPONSE_INVALID, "the streamed output usage does not match")
        return StreamResult("".join(text), tuple(proposals), final)
    finally:
        close = getattr(stream, "close", None)
        if callable(close):
            close()


def mock_stream(
    adapter: Fake,
    request: InferenceRequest,
    capability: Capability,
    *,
    session_id: str,
    count_tokens: Callable[[str], int],
    available_memory_bytes: int | None,
    cancel: Callable[[], bool],
) -> StreamResult:
    """Exercise the contract with the built-in fake. No live adapter is dispatched."""
    if type(adapter) is not Fake:
        raise OcError(R.RUNTIME_LIVE_DISABLED, "mock streaming requires the built-in fake")
    _cancelled(cancel)
    sent = preflight(
        request,
        capability,
        count_tokens=count_tokens,
        available_memory_bytes=available_memory_bytes,
    )
    reply = adapter.generate(request)
    return collect(
        (
            Started(session_id, reply.prompt_tokens),
            Delta(session_id, reply.text),
            Finished(session_id, reply.output_tokens),
        ),
        session_id=session_id,
        prompt_tokens=sent,
        output_limit=request.max_output_tokens,
        count_tokens=count_tokens,
        cancel=cancel,
    )
