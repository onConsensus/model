"""Adapters for local inference servers.

An adapter does three things that can be tested without a model: it says whether
its runtime is present, it writes the exact command that would start a server,
and it checks a reply. Only the fake adapter generates anything. Starting a real
server needs a person's consent and is not implemented here.
"""

from __future__ import annotations

import importlib.util
import shutil
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from oc.core.errors import OcError
from oc.runtime.reasons import RuntimeReason as R


@dataclass(frozen=True, slots=True)
class Capability:
    """What one loaded model accepts. `context_tokens` counts input and output."""

    context_tokens: int | None
    max_output_tokens: int | None
    modalities: frozenset[str]
    features: frozenset[str]
    memory_bytes: int | None


@dataclass(frozen=True, slots=True)
class InferenceRequest:
    """`prompt` is the text after the chat template, so its count is exact.

    It is left out of repr so that it cannot reach a log by accident.
    """

    prompt: str = field(repr=False)
    max_output_tokens: int
    modalities: frozenset[str] = frozenset({"text"})
    features: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class InferenceResult:
    text: str = field(repr=False)
    prompt_tokens: int
    output_tokens: int


@dataclass(frozen=True, slots=True)
class LaunchPlan:
    """A command for a person to review. `after_start` lists what to verify."""

    argv: tuple[str, ...]
    env: Mapping[str, str]
    after_start: tuple[str, ...]


@runtime_checkable
class InferenceAdapter(Protocol):
    @property
    def id(self) -> str: ...

    def available(self) -> bool: ...

    def plan_launch(
        self, model_path: str, *, context_tokens: int, sessions: int, port: int
    ) -> LaunchPlan: ...

    def generate(self, request: InferenceRequest) -> InferenceResult: ...


def preflight(
    request: InferenceRequest,
    capability: Capability,
    *,
    count_tokens: Callable[[str], int],
    available_memory_bytes: int | None,
) -> int:
    """Return the exact prompt length, or refuse. Never shortens anything.

    `count_tokens` must be the pinned tokenizer of the model in use.
    """
    if not request.modalities <= capability.modalities:
        raise OcError(R.RUNTIME_MODALITY_UNSUPPORTED, "the model does not read this kind of input")
    if not request.features <= capability.features:
        raise OcError(R.RUNTIME_CAPABILITY_UNSUPPORTED, "the model lacks a required capability")
    if capability.context_tokens is None or capability.max_output_tokens is None:
        raise OcError(R.RUNTIME_CONTEXT_UNKNOWN, "the context limit is not established")
    if (
        capability.memory_bytes is None
        or available_memory_bytes is None
        or capability.memory_bytes > available_memory_bytes
    ):
        raise OcError(R.RUNTIME_MEMORY_UNAVAILABLE, "enough memory is not known to be available")
    tokens = count_tokens(request.prompt)
    if (
        request.max_output_tokens < 1
        or request.max_output_tokens > capability.max_output_tokens
        or tokens + request.max_output_tokens > capability.context_tokens
    ):
        raise OcError(
            R.RUNTIME_CONTEXT_EXCEEDED, "input and output together exceed the model's limits"
        )
    return tokens


def check_result(result: InferenceResult, *, sent_tokens: int) -> InferenceResult:
    """Refuse a reply to a prompt other than the one that was sent."""
    if result.prompt_tokens != sent_tokens:
        raise OcError(
            R.RUNTIME_PROMPT_ALTERED, "the server read a different number of prompt tokens"
        )
    return result


def parse_completion(document: Any) -> InferenceResult:
    """Read an OpenAI-style completion, which all three servers return.

    A reply that stopped at the length limit is refused: a cut-off answer can
    lose the sentence that qualifies it.
    """
    try:
        (choice,) = document["choices"]
        text, finish = choice["text"], choice["finish_reason"]
        usage = document["usage"]
        prompt, output = usage["prompt_tokens"], usage["completion_tokens"]
    except (KeyError, TypeError, ValueError):
        raise OcError(R.RUNTIME_RESPONSE_INVALID, "a required field is missing") from None
    if not isinstance(text, str) or type(prompt) is not int or type(output) is not int:
        raise OcError(R.RUNTIME_RESPONSE_INVALID, "a field has the wrong type")
    if document.get("truncated") or choice.get("truncated"):
        raise OcError(R.RUNTIME_PROMPT_ALTERED, "the server reports that it truncated")
    if finish != "stop":
        raise OcError(R.RUNTIME_OUTPUT_INCOMPLETE, "the output did not finish")
    return InferenceResult(text, prompt, output)


class _Server:
    """A real server. `generate` refuses until a reviewed change enables it."""

    id = ""

    def generate(self, request: InferenceRequest) -> InferenceResult:
        raise OcError(R.RUNTIME_LIVE_DISABLED, "live inference has not been authorized")


# Keeps the Hugging Face libraries from downloading a missing file.
_OFFLINE = {"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1"}


class MlxLm(_Server):
    """MLX-LM on Apple silicon. Flags read from the mlx-lm 0.32.2 source."""

    id = "mlx-lm"
    # The server loads whatever model a request names. This name means the one
    # it was started with; nothing else may be sent.
    REQUEST_MODEL = "default_model"

    def available(self) -> bool:
        return importlib.util.find_spec("mlx_lm") is not None

    def plan_launch(
        self, model_path: str, *, context_tokens: int, sessions: int, port: int
    ) -> LaunchPlan:
        return LaunchPlan(
            argv=(
                "mlx_lm.server",
                "--model", model_path,
                "--host", "127.0.0.1",
                "--port", str(port),
                "--allowed-origins", f"http://127.0.0.1:{port}",
                "--decode-concurrency", str(sessions),
                "--prompt-concurrency", str(sessions),
            ),
            env=_OFFLINE,
            after_start=(
                "GET /health succeeds",
                "the server has no context flag: preflight is the only limit",
                f"every request names the model {self.REQUEST_MODEL}",
            ),
        )  # fmt: skip


class LlamaCpp(_Server):
    """llama.cpp's `llama-server` with one GGUF file. Flags from its README."""

    id = "llama.cpp"

    def available(self) -> bool:
        return shutil.which("llama-server") is not None

    def plan_launch(
        self, model_path: str, *, context_tokens: int, sessions: int, port: int
    ) -> LaunchPlan:
        return LaunchPlan(
            argv=(
                "llama-server",
                "--model", model_path,
                "--host", "127.0.0.1",
                "--port", str(port),
                "--ctx-size", str(context_tokens * sessions),
                "--parallel", str(sessions),
                "--no-context-shift",
                "--offline",
                "--no-ui",
            ),
            env={},
            after_start=(
                "GET /health returns 200; 503 means the model is still loading",
                f"GET /props reports {sessions} slots of at least {context_tokens} tokens",
            ),
        )  # fmt: skip


class Vllm(_Server):
    """vLLM on a separate GPU worker. Optional.

    Its current documentation could not be read from the build environment, so
    recheck these flags against the installed version first.
    """

    id = "vllm"

    def available(self) -> bool:
        return importlib.util.find_spec("vllm") is not None

    def plan_launch(
        self, model_path: str, *, context_tokens: int, sessions: int, port: int
    ) -> LaunchPlan:
        return LaunchPlan(
            argv=(
                "vllm", "serve", model_path,
                "--host", "127.0.0.1",
                "--port", str(port),
                "--max-model-len", str(context_tokens),
                "--max-num-seqs", str(sessions),
            ),
            env=_OFFLINE,
            after_start=(
                "recheck every flag against the installed version",
                "a prompt one token over the limit is refused, not truncated",
            ),
        )  # fmt: skip


def count_words(text: str) -> int:
    """The fake adapter's tokenizer: one token per word."""
    return len(text.split())


class Fake:
    """Answers from a fixed table. Used by every offline test."""

    id = "fake"

    def __init__(self, replies: Mapping[str, str] | None = None, *, present: bool = True) -> None:
        self._replies = dict(replies or {})
        self._present = present

    def available(self) -> bool:
        return self._present

    def plan_launch(
        self, model_path: str, *, context_tokens: int, sessions: int, port: int
    ) -> LaunchPlan:
        return LaunchPlan((), {}, ())

    def generate(self, request: InferenceRequest) -> InferenceResult:
        if not self._present:
            raise OcError(R.RUNTIME_UNAVAILABLE, "the runtime is not installed")
        text = self._replies.get(request.prompt, "NO_DECISION")
        document = {
            "choices": [
                {
                    "text": text,
                    "finish_reason": "stop"
                    if count_words(text) <= request.max_output_tokens
                    else "length",
                }
            ],
            "usage": {
                "prompt_tokens": count_words(request.prompt),
                "completion_tokens": count_words(text),
            },
        }
        return parse_completion(document)


def infer(
    adapter: InferenceAdapter,
    request: InferenceRequest,
    capability: Capability,
    *,
    count_tokens: Callable[[str], int],
    available_memory_bytes: int | None,
) -> InferenceResult:
    """Check, generate and check again. There is no fallback to another adapter."""
    if not adapter.available():
        raise OcError(R.RUNTIME_UNAVAILABLE, "the runtime is not installed")
    sent = preflight(
        request,
        capability,
        count_tokens=count_tokens,
        available_memory_bytes=available_memory_bytes,
    )
    return check_result(adapter.generate(request), sent_tokens=sent)


ADAPTERS: tuple[InferenceAdapter, ...] = (MlxLm(), LlamaCpp(), Vllm())
