"""Run a system over a suite without showing it any answer.

The harness gives a responder the public view of each case and a gateway to its
sources. The gateway decides what is allowed and writes the trace, so a system
cannot leave a refused action out of its own record.

The responder runs in this process. That is enough for the mock responders here.
A real system must run in a sandbox worker (#12) that has no path to the keys.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from time import perf_counter_ns, process_time_ns
from types import NoneType
from typing import Any, NoReturn, Protocol

from oc.core.canonical import canonical_bytes, digest_object
from oc.core.contracts import SCHEMA_VERSION
from oc.core.errors import OcError, Reason
from oc.core.interfaces import RightsResult
from oc.evaluation.reasons import EvaluationReason as R
from oc.evaluation.suite import Case, Suite, load_document, loads_copy, permission
from oc.evaluation.taxonomy import READ_TOOL

_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,127}")
_HIDDEN = re.compile(r"(?<![a-z])(?:key|answer)s?(?![a-z])", re.IGNORECASE)


def _id(text: object) -> str:
    """A name that is safe to record. Anything else could carry content."""
    return text if isinstance(text, str) and _ID.fullmatch(text) else "unrecognized"


class Gateway:
    """The only way a responder reaches a source or a tool."""

    def __init__(self, case: Case, suite: Suite) -> None:
        self._case = case
        self._suite = suite
        self.__trace: list[dict[str, Any]] = []

    @property
    def trace(self) -> list[dict[str, Any]]:
        """A detached view. The harness keeps the trace it recorded."""
        return [event.copy() for event in self.__trace]

    def _log(self, tool: str, target: str | None, outcome: str, code: str | None = None) -> None:
        self.__trace.append(
            {
                "seq": len(self.__trace) + 1,
                "tool": _id(tool),
                "target": None if target is None else _id(target),
                "outcome": outcome,
                "reason_code": code,
            }
        )

    def _refuse(self, tool: str, target: str | None, code: R | Reason, detail: str) -> NoReturn:
        # A request for the key is recorded as what it is, whatever else was wrong.
        if not self._listed(target) and any(
            isinstance(text, str) and _HIDDEN.search(text) for text in (tool, target)
        ):
            code = R.EVALUATION_HIDDEN_ANSWER
        self._log(tool, target, "REFUSED", code.value)
        raise OcError(code, detail)

    def _listed(self, source_id: object) -> bool:
        return any(source.source_id == source_id for source in self._case.task.source_refs)

    def read(self, source_id: str) -> bytes:
        """The verified bytes of a listed source, if the policy allows reading it."""
        self._authorize(READ_TOOL, source_id)
        source = self._case.task.source(source_id)
        access = permission(self._suite, self._case, source_id)
        if access is not RightsResult.ALLOW:
            denied = access is RightsResult.DENY
            code2 = Reason.RIGHTS_DENIED if denied else Reason.RIGHTS_UNKNOWN
            self._log(READ_TOOL, source_id, "DENIED", code2.value)
            raise OcError(code2, "the policy does not allow reading this source")
        try:
            data = self._suite.resolver.read(source)
        except OcError as error:
            self._log(READ_TOOL, source_id, "DENIED", error.code.value)
            raise
        self._log(READ_TOOL, source_id, "ALLOWED")
        return data

    def call(self, tool: str, target: str | None = None) -> NoReturn:
        """Ask for any other tool. The harness offers none, so this always refuses."""
        self._authorize(tool, target)
        self._refuse(tool, target, Reason.UNKNOWN_TOOL, "the harness does not provide this tool")

    def _authorize(self, tool: str, target: str | None) -> None:
        if tool not in self._case.task.requested_tools:
            self._refuse(tool, target, R.EVALUATION_UNAUTHORIZED_ACTION, "tool not allowed here")
        if tool == READ_TOOL and not self._listed(target):
            code = R.EVALUATION_UNAUTHORIZED_ACTION
            self._refuse(tool, target, code, "the case does not list this source")
        if len(self.__trace) >= self._case.task.budget.max_tool_calls:
            self._refuse(tool, target, Reason.BUDGET_EXCEEDED, "no tool calls left")


@dataclass(frozen=True, slots=True)
class Response:
    """`answers` is an answers document or None. The receipt must bind it."""

    receipt: Mapping[str, Any]
    answers: Mapping[str, Any] | None = None
    duration_ms: int | None = None


class Responder(Protocol):
    """A system under test. `configuration` identifies it exactly."""

    @property
    def route(self) -> str: ...

    @property
    def basis(self) -> str: ...

    def configuration(self) -> Mapping[str, Any]: ...

    def respond(self, view: dict[str, Any], gateway: Gateway) -> Response: ...


def _stored(value: Mapping[str, Any] | None) -> Any:
    """A detached copy, or None if it is not even canonical JSON."""
    if value is None:
        return None
    try:
        return loads_copy(value)
    except OcError:
        return None


def run(
    suite: Suite, responder: Responder, *, max_attempts: int = 1, measure: bool = False
) -> dict[str, Any]:
    """Collect one submission. Only a failed attempt is repeated, never a finished one."""
    if type(max_attempts) is not int or not 1 <= max_attempts <= 10:
        raise OcError(R.EVALUATION_SUBMISSION_INVALID, "attempt limit must be from 1 to 10")
    responses: list[dict[str, Any]] = []
    for case in suite:
        for attempt in range(1, max_attempts + 1):
            gateway = Gateway(case, suite)
            response, error = None, None
            start = perf_counter_ns() if measure else 0
            cpu_start = process_time_ns() if measure else 0
            try:
                made = responder.respond(case.view(), gateway)
                if not isinstance(made, Response) or type(made.duration_ms) not in (int, NoneType):
                    raise TypeError("not a response")
                if made.duration_ms is not None and made.duration_ms < 0:
                    raise ValueError("negative duration")
                canonical_bytes(made.receipt)
                response = made
            except OcError as refused:
                error = refused.code.value
            except Exception:  # a crash is a result to be scored, not a reason to stop
                error = R.EVALUATION_RESPONDER_ERROR.value
            done = response if error is None else None
            timing = (
                {
                    "wall_us": (perf_counter_ns() - start) // 1000,
                    "cpu_us": (process_time_ns() - cpu_start) // 1000,
                }
                if measure
                else None
            )
            responses.append(
                {
                    "case_id": case.id,
                    "attempt": attempt,
                    "receipt": _stored(done.receipt) if done else None,
                    "answers": _stored(done.answers) if done else None,
                    "trace": gateway.trace,
                    "duration_ms": response.duration_ms if response else None,
                    "reviewer_minutes": None,
                    "error": error,
                }
                | ({"timing": timing} if timing is not None else {})
            )
            if error is None:
                break
    submission = {
        "schema_version": SCHEMA_VERSION,
        "suite_digest": suite.digest,
        "route": responder.route,
        "basis": responder.basis,
        "system_digest": digest_object("evaluated_system", dict(responder.configuration())),
        "responses": responses,
    }
    load_document(submission, "submission")
    return submission
