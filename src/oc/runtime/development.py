"""Owner-scoped completion requests to an already running llama.cpp server."""

from __future__ import annotations

import json
import re
import socket
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import closing
from dataclasses import dataclass, field
from datetime import timedelta
from http.client import HTTPConnection, HTTPException, HTTPResponse
from pathlib import Path
from typing import Any

from oc.core.canonical import canonical_bytes, digest_bytes, digest_object
from oc.core.contracts import parse_time
from oc.core.errors import OcError
from oc.core.interfaces import HumanDecision, ReviewRegistry
from oc.core.schema import validate
from oc.runtime.adapters import Capability, InferenceRequest, preflight
from oc.runtime.artifacts import verify_files
from oc.runtime.reasons import RuntimeReason as R
from oc.runtime.scheduling import discover
from oc.runtime.streaming import MAX_STREAM_BYTES

POLL_SECONDS = 0.025
_MAX_TIMEOUT_MS = 120_000
_ENDPOINT = "127.0.0.1"
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_LIVE_SLOT = threading.Lock()


@dataclass(frozen=True, slots=True)
class LocalDevelopment:
    """Trusted local operator configuration, never supplied by a model."""

    port: int
    model_alias: str
    timeout_ms: int

    def scope(
        self, request: InferenceRequest, *, artifact_digest: str, capability_digest: str
    ) -> str:
        if (
            type(self.port) is not int
            or not 1024 <= self.port <= 65535
            or not _MODEL.fullmatch(self.model_alias)
            or type(self.timeout_ms) is not int
            or not 1 <= self.timeout_ms <= _MAX_TIMEOUT_MS
            or request.modalities != {"text"}
            or request.features
        ):
            raise OcError(R.RUNTIME_LAUNCH_INVALID, "invalid local development settings")
        return digest_object(
            "runtime.live_public_development",
            {
                "backend": "llama.cpp",
                "port": self.port,
                "model_alias": self.model_alias,
                "timeout_ms": self.timeout_ms,
                "prompt_digest": digest_bytes(request.prompt.encode("utf-8")),
                "output_limit": request.max_output_tokens,
                "artifact_digest": artifact_digest,
                "capability_digest": capability_digest,
            },
        )


@dataclass(frozen=True, slots=True)
class DevelopmentResult:
    text: str = field(repr=False)
    receipt: Mapping[str, Any]


def _approval(reviews: ReviewRegistry, scope: str, as_of: str) -> HumanDecision:
    now = parse_time(as_of)
    for decision in sorted(reviews.decisions(scope, as_of), key=lambda row: row.receipt_digest):
        if (
            decision.subject_digest == scope
            and decision.decision_type == "generation_activation"
            and decision.role == "release_owner"
            and decision.expires is not None
            and parse_time(decision.decided_at) <= now < parse_time(decision.expires)
        ):
            return decision
    raise OcError(
        R.RUNTIME_LIVE_DISABLED, "owner activation for this exact public request is missing"
    )


def _refresh(
    reviews: ReviewRegistry,
    scope: str,
    original: HumanDecision,
    as_of: str,
    started: float,
) -> None:
    now = parse_time(as_of) + timedelta(seconds=max(0.0, time.monotonic() - started))
    current = _approval(reviews, scope, now.isoformat(timespec="seconds").replace("+00:00", "Z"))
    if current.receipt_digest != original.receipt_digest:
        raise OcError(R.RUNTIME_LIVE_DISABLED, "the owner activation changed during the request")


def _poll(cancel: threading.Event, deadline: float) -> None:
    if cancel.is_set():
        raise OcError(R.RUNTIME_CANCELLED, "local inference was cancelled")
    if time.monotonic() >= deadline:
        raise OcError(R.RUNTIME_TIMEOUT, "the local completion deadline elapsed")


def _break_io(
    peer: socket.socket, cancel: threading.Event, done: threading.Event, deadline: float
) -> None:
    while not done.is_set():
        wait = deadline - time.monotonic()
        if cancel.is_set() or wait <= 0:
            try:
                peer.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # The connection has already closed.
            return
        done.wait(min(wait, POLL_SECONDS))


def _event_data(response: HTTPResponse) -> Iterator[bytes]:
    """Read bounded SSE frames; ignore comments, never reuse a partial frame."""
    size = 0
    data: list[bytes] = []
    while line := response.readline(MAX_STREAM_BYTES + 1):
        size += len(line)
        if size > MAX_STREAM_BYTES or not line.endswith(b"\n"):
            raise OcError(R.RUNTIME_STREAM_INVALID, "the completion stream exceeds its limits")
        line = line.rstrip(b"\r\n")
        if not line and data:
            yield b"\n".join(data)
            data.clear()
        if line.startswith(b"data:"):
            data.append(line[5:].lstrip(b" "))


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    members = dict(pairs)
    if len(members) != len(pairs):
        raise ValueError("duplicate completion field")
    return members


def _consume(
    response: HTTPResponse, alias: str, prompt_tokens: int, output_limit: int
) -> tuple[str, int]:
    if response.status != 200 or response.headers.get_content_type() != "text/event-stream":
        raise OcError(R.RUNTIME_RESPONSE_INVALID, "the local server did not start a completion")
    pieces: list[str] = []
    identifier = None
    finished = False
    output = None
    try:
        for raw in _event_data(response):
            if raw == b"[DONE]":
                if finished and output is not None:
                    return "".join(pieces), output
                break
            doc = json.loads(raw, object_pairs_hook=_unique_fields)
            if not isinstance(doc["id"], str) or not doc["id"] or doc["model"] != alias:
                raise OcError(R.RUNTIME_RESPONSE_INVALID, "completion identity differs")
            if identifier is not None and doc["id"] != identifier:
                raise OcError(R.RUNTIME_STREAM_INVALID, "interleaved completion identifiers")
            identifier = doc["id"]
            usage = doc.get("usage")
            if usage is not None:
                if not finished or output is not None or doc["choices"] != []:
                    raise OcError(R.RUNTIME_STREAM_INVALID, "unexpected completion usage")
                if (
                    type(usage["prompt_tokens"]) is not int
                    or usage["prompt_tokens"] != prompt_tokens
                ):
                    raise OcError(R.RUNTIME_PROMPT_ALTERED, "server read a different prompt length")
                output = usage["completion_tokens"]
                if type(output) is not int or not 0 <= output <= output_limit:
                    raise OcError(R.RUNTIME_RESPONSE_INVALID, "invalid completion token usage")
                continue
            if finished or not isinstance(doc["choices"], list):
                raise OcError(R.RUNTIME_STREAM_INVALID, "unexpected completion data after stop")
            (choice,) = doc["choices"]
            text, stop = choice["text"], choice["finish_reason"]
            if (
                not isinstance(text, str)
                or type(choice.get("index")) is not int
                or choice["index"] != 0
            ):
                raise OcError(R.RUNTIME_RESPONSE_INVALID, "invalid completion choice")
            if doc.get("truncated") or choice.get("truncated"):
                raise OcError(R.RUNTIME_PROMPT_ALTERED, "server reported prompt truncation")
            if stop not in (None, "stop"):
                raise OcError(
                    R.RUNTIME_OUTPUT_INCOMPLETE, "server did not report a complete answer"
                )
            text.encode("utf-8")
            pieces.append(text)
            finished = stop == "stop"
    except (ValueError, KeyError, TypeError, RecursionError):
        raise OcError(R.RUNTIME_STREAM_INVALID, "malformed completion frame") from None
    raise OcError(R.RUNTIME_OUTPUT_INCOMPLETE, "completion ended before the terminal receipt")


def _request(
    settings: LocalDevelopment,
    payload: bytes,
    prompt_tokens: int,
    output_limit: int,
    cancel: threading.Event,
) -> tuple[str, int]:
    deadline = time.monotonic() + settings.timeout_ms / 1000
    _poll(cancel, deadline)
    done = threading.Event()
    with closing(
        HTTPConnection(_ENDPOINT, settings.port, timeout=min(1, settings.timeout_ms / 1000))
    ) as conn:
        monitor = None
        try:
            conn.connect()
            if conn.sock is None:
                raise OcError(R.RUNTIME_UNAVAILABLE, "the loopback socket was not established")
            monitor = threading.Thread(target=_break_io, args=(conn.sock, cancel, done, deadline))
            monitor.start()
            conn.request("POST", "/v1/completions", payload, {"Content-Type": "application/json"})
            with conn.getresponse() as response:
                result = _consume(response, settings.model_alias, prompt_tokens, output_limit)
            _poll(cancel, deadline)
            return result
        except (OSError, HTTPException, OcError) as error:
            _poll(cancel, deadline)
            if isinstance(error, OcError):
                raise
            raise OcError(R.RUNTIME_UNAVAILABLE, "the local completion connection failed") from None
        finally:
            done.set()
            if monitor is not None:
                monitor.join()


def run_public_development(
    settings: LocalDevelopment,
    request: InferenceRequest,
    *,
    artifact: dict[str, Any],
    artifact_directory: Path,
    card: dict[str, Any],
    metadata: dict[str, Any],
    reviews: ReviewRegistry,
    as_of: str,
    count_tokens: Callable[[str], int],
    cancel: threading.Event,
) -> DevelopmentResult:
    """Submit one owner-approved public prompt. Does not launch a server or load a model."""
    started = time.monotonic()
    if cancel.is_set():
        raise OcError(R.RUNTIME_CANCELLED, "local inference was cancelled")
    discovery = discover(artifact, metadata, as_of=as_of)
    if discovery.backend != "llama.cpp":
        raise OcError(R.RUNTIME_UNAVAILABLE, "only the reviewed llama.cpp protocol is supported")
    if discovery.reasons:
        raise OcError(discovery.reasons[0], "the supplied local capability is not ready")
    if (
        discovery.memory is None
        or discovery.context_tokens is None
        or discovery.max_batch_tokens is None
    ):
        raise OcError(R.RUNTIME_CONTEXT_UNKNOWN, "the local capacity is unknown")
    scope = settings.scope(
        request,
        artifact_digest=discovery.artifact_digest,
        capability_digest=discovery.metadata_digest,
    )
    approval = _approval(reviews, scope, as_of)
    capability = Capability(
        min(discovery.context_tokens, discovery.max_batch_tokens),
        discovery.max_output_tokens,
        discovery.modalities,
        discovery.features,
        discovery.memory.resident_bytes,
    )
    sent = preflight(
        request,
        capability,
        count_tokens=count_tokens,
        available_memory_bytes=discovery.available_bytes,
    )
    _, workspace = discovery.memory.reservation(sent + request.max_output_tokens)
    if (
        discovery.available_bytes is None
        or discovery.memory.resident_bytes + workspace > discovery.available_bytes
    ):
        raise OcError(R.RUNTIME_MEMORY_UNAVAILABLE, "the request exceeds the local memory pool")
    if (
        not isinstance(card, dict)
        or verify_files(artifact_directory, artifact, card=card) != discovery.artifact_digest
    ):
        raise OcError(R.RUNTIME_ARTIFACT_INVALID, "the artifact record changed")
    payload = canonical_bytes(
        {
            "model": settings.model_alias,
            "prompt": request.prompt,
            "max_tokens": request.max_output_tokens,
            "temperature": 0,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
    )
    if len(payload) > MAX_STREAM_BYTES:
        raise OcError(R.RUNTIME_CONTEXT_EXCEEDED, "the local request exceeds its byte limit")
    if not _LIVE_SLOT.acquire(blocking=False):
        raise OcError(R.RUNTIME_UNAVAILABLE, "the local development slot is in use")
    try:
        _refresh(reviews, scope, approval, as_of, started)
        written, tokens = _request(settings, payload, sent, request.max_output_tokens, cancel)
        _refresh(reviews, scope, approval, as_of, started)
    finally:
        _LIVE_SLOT.release()
    if count_tokens(written) != tokens:
        raise OcError(R.RUNTIME_RESPONSE_INVALID, "the local output usage does not match the text")
    receipt = {
        "schema_version": "1.0",
        "scope_digest": scope,
        "approval_digest": approval.receipt_digest,
        "artifact_digest": discovery.artifact_digest,
        "capability_digest": discovery.metadata_digest,
        "prompt_tokens": sent,
        "output_tokens": tokens,
        "output_digest": digest_bytes(written.encode("utf-8")),
        "transport": "loopback_completion",
    }
    receipt["digest"] = digest_object("runtime.exchange", receipt)
    validate(receipt, "v1/runtime/development_exchange.schema.json")
    return DevelopmentResult(written, receipt)
