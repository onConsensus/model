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
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from oc.core.errors import OcError
from oc.runtime.hardware import BACKENDS, Accelerator, Hardware
from oc.runtime.reasons import RuntimeReason as R


@dataclass(frozen=True, slots=True)
class Capability:
    """What one loaded model accepts. `context_tokens` counts input and output."""

    context_tokens: int | None
    max_output_tokens: int | None
    modalities: frozenset[str]
    features: frozenset[str]
    memory_bytes: int | None
    accelerator: Accelerator | None = None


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
    accelerator: Accelerator | None = None


@runtime_checkable
class InferenceAdapter(Protocol):
    @property
    def id(self) -> str: ...

    def available(self) -> bool: ...

    def plan_launch(
        self,
        model_path: str,
        *,
        context_tokens: int,
        sessions: int,
        port: int,
        accelerator: Accelerator | None = None,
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
    if any(
        type(value) is not int or value < 1
        for value in (capability.context_tokens, capability.max_output_tokens)
    ):
        raise OcError(R.RUNTIME_CONTEXT_UNKNOWN, "the context limit is invalid")
    if (
        capability.memory_bytes is None
        or available_memory_bytes is None
        or type(capability.memory_bytes) is not int
        or type(available_memory_bytes) is not int
        or min(capability.memory_bytes, available_memory_bytes) < 0
        or capability.memory_bytes > available_memory_bytes
    ):
        raise OcError(R.RUNTIME_MEMORY_UNAVAILABLE, "enough memory is not known to be available")
    tokens = count_tokens(request.prompt)
    if type(tokens) is not int or tokens < 0:
        raise OcError(R.RUNTIME_RESPONSE_INVALID, "the pinned tokenizer returned an invalid count")
    if (
        type(request.max_output_tokens) is not int
        or request.max_output_tokens < 1
        or request.max_output_tokens > capability.max_output_tokens
        or tokens + request.max_output_tokens > capability.context_tokens
    ):
        raise OcError(
            R.RUNTIME_CONTEXT_EXCEEDED, "input and output together exceed the model's limits"
        )
    return tokens


def check_result(result: InferenceResult, *, sent_tokens: int) -> InferenceResult:
    """Refuse a reply to a prompt other than the one that was sent."""
    if type(result.prompt_tokens) is not int:
        raise OcError(
            R.RUNTIME_RESPONSE_INVALID, "the reported prompt token count is not an integer"
        )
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
    if prompt < 0 or output < 0:
        raise OcError(R.RUNTIME_RESPONSE_INVALID, "a token count is negative")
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

    def _plan_target(
        self,
        model_path: str,
        context_tokens: int,
        sessions: int,
        port: int,
        accelerator: Accelerator,
    ) -> None:
        if accelerator not in BACKENDS[self.id]:
            raise OcError(
                R.RUNTIME_ACCELERATOR_UNAVAILABLE, "the runtime does not support this target"
            )
        if (
            not Path(model_path).is_absolute()
            or any(ord(char) < 32 for char in model_path)
            or any(
                type(value) is not int or value < 1 for value in (context_tokens, sessions, port)
            )
            or port > 65535
        ):
            raise OcError(
                R.RUNTIME_LAUNCH_INVALID, "use an absolute local path and valid launch limits"
            )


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
        self,
        model_path: str,
        *,
        context_tokens: int,
        sessions: int,
        port: int,
        accelerator: Accelerator | None = None,
    ) -> LaunchPlan:
        target = accelerator or Accelerator.METAL
        self._plan_target(model_path, context_tokens, sessions, port, target)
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
            env=dict(_OFFLINE),
            after_start=(
                "GET /health succeeds",
                "the server has no context flag: preflight is the only limit",
                f"every request names the model {self.REQUEST_MODEL}",
            ),
            accelerator=target,
        )  # fmt: skip


class LlamaCpp(_Server):
    """llama.cpp's `llama-server` with one GGUF file. Flags from its README."""

    id = "llama.cpp"

    def available(self) -> bool:
        return shutil.which("llama-server") is not None

    def plan_launch(
        self,
        model_path: str,
        *,
        context_tokens: int,
        sessions: int,
        port: int,
        accelerator: Accelerator | None = None,
    ) -> LaunchPlan:
        target = accelerator or Accelerator.CPU
        self._plan_target(model_path, context_tokens, sessions, port, target)
        return LaunchPlan(
            argv=(
                "llama-server",
                "--model", model_path,
                "--host", "127.0.0.1",
                "--port", str(port),
                "--ctx-size", str(context_tokens * sessions),
                "--parallel", str(sessions),
                "--n-gpu-layers", "0" if target is Accelerator.CPU else "999",
                "--no-context-shift",
                "--offline",
                "--no-ui",
            ),
            env={},
            after_start=(
                "GET /health returns 200; 503 means the model is still loading",
                f"GET /props reports {sessions} slots of at least {context_tokens} tokens",
                f"the binary and process use the declared {target.value} target",
            ),
            accelerator=target,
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
        self,
        model_path: str,
        *,
        context_tokens: int,
        sessions: int,
        port: int,
        accelerator: Accelerator | None = None,
    ) -> LaunchPlan:
        target = accelerator or Accelerator.CUDA
        self._plan_target(model_path, context_tokens, sessions, port, target)
        return LaunchPlan(
            argv=(
                "vllm", "serve", model_path,
                "--host", "127.0.0.1",
                "--port", str(port),
                "--max-model-len", str(context_tokens),
                "--max-num-seqs", str(sessions),
                "--load-format", "safetensors",
            ),
            env=dict(_OFFLINE),
            after_start=(
                "recheck every flag against the installed version",
                "verify the actual KV pool fits the approved CUDA memory allocation",
                "a prompt one token over the limit is refused, not truncated",
            ),
            accelerator=target,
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
        self,
        model_path: str,
        *,
        context_tokens: int,
        sessions: int,
        port: int,
        accelerator: Accelerator | None = None,
    ) -> LaunchPlan:
        return LaunchPlan((), {}, (), accelerator)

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
    hardware: Hardware | None = None,
) -> InferenceResult:
    """Check, generate and check again. There is no fallback to another adapter."""
    if not adapter.available():
        raise OcError(R.RUNTIME_UNAVAILABLE, "the runtime is not installed")
    if hardware is not None and hardware.accelerator not in BACKENDS.get(adapter.id, ()):
        raise OcError(R.RUNTIME_ACCELERATOR_UNAVAILABLE, "the runtime cannot use the supplied pool")
    if capability.accelerator is not None and (
        hardware is None
        or hardware.accelerator != capability.accelerator
        or hardware.accelerator not in BACKENDS.get(adapter.id, ())
    ):
        raise OcError(R.RUNTIME_ACCELERATOR_UNAVAILABLE, "the required target is unavailable")
    sent = preflight(
        request,
        capability,
        count_tokens=count_tokens,
        available_memory_bytes=hardware.available_memory_bytes
        if hardware
        else available_memory_bytes,
    )
    result = check_result(adapter.generate(request), sent_tokens=sent)
    if (
        type(result.output_tokens) is not int
        or not 0 <= result.output_tokens <= request.max_output_tokens
    ):
        raise OcError(
            R.RUNTIME_RESPONSE_INVALID, "the reported output count exceeds the request budget"
        )
    return result


ADAPTERS: tuple[InferenceAdapter, ...] = (MlxLm(), LlamaCpp(), Vllm())
