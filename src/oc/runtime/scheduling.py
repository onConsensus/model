"""Offline capability discovery, memory accounting and bounded local batching."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import SCHEMA_VERSION, parse_time
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.runtime.adapters import ADAPTERS
from oc.runtime.artifacts import FORMATS, WEIGHTS, check_record
from oc.runtime.hardware import BACKENDS, Accelerator
from oc.runtime.reasons import RuntimeReason as R

# This table bounds the formats this planner understands. Backend metadata must
# still identify the exact build and report the model it actually inspected.
QUANTIZATION = {
    "fake": {"synthetic": 4, "none": 16},
    "gguf": {"q4_k_m": 4, "q8_0": 8, "f16": 16, "bf16": 16},
    "mlx": {"affine": 4, "affine8": 8, "fp16": 16, "bf16": 16},
    "safetensors": {"awq": 4, "gptq": 4, "fp16": 16, "bf16": 16},
}
PROFILES: dict[str, tuple[int, frozenset[str]]] = {
    "document_retrieval": (0, frozenset()),
    "scientific_explanation": (1, frozenset({"citations"})),
    "mathematical_reasoning": (2, frozenset({"citations"})),
    "code_reasoning": (3, frozenset({"citations", "code"})),
}
POOL_KIND = {Accelerator.CPU: "system", Accelerator.METAL: "unified", Accelerator.CUDA: "vram"}


def _ceil(value: int, divisor: int) -> int:
    return -(-value // divisor)


@dataclass(frozen=True, slots=True)
class MemoryModel:
    """Full-attention decoder on one pool, all weights resident."""

    weight_bytes: int
    shared_workspace_bytes: int
    kv_token_bytes: int
    kv_block_tokens: int
    session_workspace_bytes: int

    @property
    def resident_bytes(self) -> int:
        return self.weight_bytes + self.shared_workspace_bytes

    def reservation(self, tokens: int) -> tuple[int, int]:
        blocks = _ceil(tokens, self.kv_block_tokens)
        kv_bytes = blocks * self.kv_block_tokens * self.kv_token_bytes
        return kv_bytes, kv_bytes + self.session_workspace_bytes


@dataclass(frozen=True, slots=True)
class Discovery:
    artifact_digest: str
    metadata_digest: str
    backend: str
    accelerator: Accelerator
    pool_id: str
    build_digest: str | None
    available_bytes: int | None
    context_tokens: int | None
    max_output_tokens: int | None
    max_sessions: int | None
    max_batch_tokens: int | None
    modalities: frozenset[str]
    features: frozenset[str]
    memory: MemoryModel | None
    reasons: tuple[R, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "artifact_digest": self.artifact_digest,
            "metadata_digest": self.metadata_digest,
            "backend": self.backend,
            "accelerator": self.accelerator.value,
            "pool_id": self.pool_id,
            "pool_kind": POOL_KIND[self.accelerator],
            "build_digest": self.build_digest,
            "available_bytes": self.available_bytes,
            "context_tokens": self.context_tokens,
            "max_output_tokens": self.max_output_tokens,
            "max_sessions": self.max_sessions,
            "max_batch_tokens": self.max_batch_tokens,
            "modalities": sorted(self.modalities),
            "features": sorted(self.features),
            "memory": None
            if self.memory is None
            else {
                "basis": "ESTIMATED",
                "weight_bytes": self.memory.weight_bytes,
                "resident_bytes": self.memory.resident_bytes,
                "kv_token_bytes": self.memory.kv_token_bytes,
                "kv_block_tokens": self.memory.kv_block_tokens,
                "session_workspace_bytes": self.memory.session_workspace_bytes,
            },
            "reason_codes": [reason.value for reason in self.reasons],
        }


def discover(artifact: Any, metadata: Any, *, as_of: str) -> Discovery:
    """Interpret supplied metadata only. Inspect neither the host nor the weights."""
    validate(metadata, "v1/runtime/local_capability.schema.json")
    artifact_id = check_record(artifact)
    if artifact_id != metadata["artifact_digest"]:
        raise OcError(R.RUNTIME_ARTIFACT_INVALID, "capability metadata names another artifact")
    now = parse_time(as_of)
    recorded = parse_time(metadata["recorded_at"])
    expires = parse_time(metadata["valid_until"])
    if recorded >= expires:
        raise OcError(R.RUNTIME_PLANNING_INVALID, "capability validity window is empty")
    reasons: set[R] = set()
    if not recorded <= now < expires:
        reasons.add(R.RUNTIME_CAPABILITY_STALE)
    target = Accelerator(metadata["accelerator"])
    backend = metadata["backend"]
    if target not in BACKENDS[backend]:
        reasons.add(R.RUNTIME_ACCELERATOR_UNAVAILABLE)
    if metadata["present"] is not True or metadata["build_digest"] is None:
        reasons.add(R.RUNTIME_UNAVAILABLE)
    limits = ("context_tokens", "max_output_tokens", "max_sessions", "max_batch_tokens")
    if any(metadata[key] is None for key in limits):
        reasons.add(R.RUNTIME_CONTEXT_UNKNOWN)
    if metadata["available_bytes"] is None:
        reasons.add(R.RUNTIME_MEMORY_UNAVAILABLE)

    fmt, quantization = artifact["format"], artifact["quantization"]
    compatible = (
        FORMATS[backend] == fmt
        and QUANTIZATION[fmt].get(quantization["method"]) == quantization["bits"]
    )
    if not compatible:
        reasons.add(R.RUNTIME_QUANTIZATION_UNSUPPORTED)
    layout = metadata["layout"]
    memory = None
    if layout is None:
        reasons.add(R.RUNTIME_MEMORY_UNKNOWN)
    elif compatible:
        weight_suffix = WEIGHTS.get(fmt)
        packed = sum(
            item["size"]
            for item in artifact["files"]
            if weight_suffix is not None and item["path"].lower().endswith(weight_suffix)
        )
        weight = _ceil(layout["parameter_count"] * quantization["bits"], 8)
        kv = _ceil(
            2
            * layout["layers"]
            * layout["kv_heads"]
            * layout["head_dimension"]
            * layout["kv_bits"],
            8,
        )
        memory = MemoryModel(
            max(packed, weight) + layout["weight_overhead_bytes"],
            layout["shared_workspace_bytes"],
            kv,
            layout["kv_block_tokens"],
            layout["session_workspace_bytes"],
        )
    return Discovery(
        artifact_id,
        digest_object("runtime_local_capability", metadata),
        backend,
        target,
        metadata["pool_id"],
        metadata["build_digest"],
        metadata["available_bytes"],
        metadata["context_tokens"],
        metadata["max_output_tokens"],
        metadata["max_sessions"],
        metadata["max_batch_tokens"],
        frozenset(metadata["modalities"]),
        frozenset(metadata["features"]),
        memory,
        tuple(sorted(reasons)),
    )


@dataclass(slots=True)
class Wave:
    workload: str
    reserved_bytes: int
    allocated_tokens: int
    slot_tokens: int
    jobs: list[dict[str, Any]]


def _schedule_job(discovery: Discovery, job: Any, waves: list[Wave]) -> list[str]:
    reasons = set(discovery.reasons)
    features = PROFILES[job["workload"]][1] | set(job["features"])
    if not features <= discovery.features:
        reasons.add(R.RUNTIME_CAPABILITY_UNSUPPORTED)
    if not set(job["modalities"]) <= discovery.modalities:
        reasons.add(R.RUNTIME_MODALITY_UNSUPPORTED)
    tokens = job["input_tokens"] + job["output_tokens"]
    if job["output_tokens"] < 1:
        reasons.add(R.RUNTIME_CONTEXT_EXCEEDED)
    if (
        (discovery.context_tokens is not None and tokens > discovery.context_tokens)
        or (
            discovery.max_output_tokens is not None
            and job["output_tokens"] > discovery.max_output_tokens
        )
        or (discovery.max_batch_tokens is not None and tokens > discovery.max_batch_tokens)
    ):
        reasons.add(R.RUNTIME_CONTEXT_EXCEEDED)
    limits = (
        discovery.memory,
        discovery.available_bytes,
        discovery.max_sessions,
        discovery.max_batch_tokens,
    )
    if reasons:
        return [r.value for r in sorted(reasons)]
    memory, free, sessions, batch_tokens = limits
    if memory is None or free is None or sessions is None or batch_tokens is None:
        return [R.RUNTIME_CONTEXT_UNKNOWN.value]
    kv, additional = memory.reservation(tokens)
    if memory.resident_bytes + additional > free:
        return [R.RUNTIME_MEMORY_UNAVAILABLE.value]
    row = {
        "job_id": job["job_id"],
        "context_tokens": tokens,
        "input_tokens": job["input_tokens"],
        "output_tokens": job["output_tokens"],
        "kv_bytes": kv,
        "session_bytes": additional,
    }
    for wave in waves:
        if wave.workload != job["workload"] or len(wave.jobs) == sessions:
            continue
        slots = len(wave.jobs) + 1
        width = max(wave.slot_tokens, tokens)
        allocated = width * slots
        reserved = memory.resident_bytes + memory.reservation(width)[1] * slots
        if allocated <= batch_tokens and reserved <= free:
            wave.slot_tokens = width
            wave.allocated_tokens = allocated
            wave.reserved_bytes = reserved
            wave.jobs.append(row)
            break
    else:
        waves.append(
            Wave(job["workload"], memory.resident_bytes + additional, tokens, tokens, [row])
        )
    return []


def schedule(artifact: Any, metadata: Any, request: Any) -> dict[str, Any]:
    """Pack same-workload sessions into sequential waves on one physical pool."""
    validate(request, "v1/runtime/batch_request.schema.json")
    discovered = discover(artifact, metadata, as_of=request["as_of"])
    jobs = sorted(request["jobs"], key=lambda j: (PROFILES[j["workload"]][0], j["job_id"]))
    if len({job["job_id"] for job in jobs}) != len(jobs):
        raise OcError(R.RUNTIME_PLANNING_INVALID, "request IDs must be unique")
    waves: list[Wave] = []
    exact, refused = [], []
    for job in jobs:
        if job["workload"] == "document_retrieval":
            exact.append(job["job_id"])
            continue
        reasons = _schedule_job(discovered, job, waves)
        if reasons:
            refused.append({"job_id": job["job_id"], "reason_codes": reasons})
    body = {
        "schema_version": SCHEMA_VERSION,
        "as_of": request["as_of"],
        "request_digest": digest_object("runtime_batch_request", request | {"jobs": jobs}),
        "capability": discovered.to_dict(),
        "waves": [
            {
                "workload": wave.workload,
                "reserved_bytes": wave.reserved_bytes,
                "allocated_tokens": wave.allocated_tokens,
                "slot_tokens": wave.slot_tokens,
                "jobs": wave.jobs,
            }
            for wave in waves
        ],
        "exact_retrieval": exact,
        "refused": refused,
        "authorizes_execution": False,
    }
    plan = body | {"plan_digest": digest_object("runtime_batch_plan", body)}
    validate(plan, "v1/runtime/batch_plan.schema.json")
    return plan


def review_launch(plan: Any, model_path: str, *, wave_index: int, port: int) -> dict[str, Any]:
    """Render a reviewable command for one planned wave without touching the model path."""
    validate(plan, "v1/runtime/batch_plan.schema.json")
    body = {key: value for key, value in plan.items() if key != "plan_digest"}
    if plan["plan_digest"] != digest_object("runtime_batch_plan", body):
        raise OcError(R.RUNTIME_PLANNING_INVALID, "the batch plan was changed")
    if type(wave_index) is not int or not 0 <= wave_index < len(plan["waves"]):
        raise OcError(R.RUNTIME_LAUNCH_INVALID, "the planned wave does not exist")
    capability = plan["capability"]
    backend = capability["backend"]
    target = Accelerator(capability["accelerator"])
    wave = plan["waves"][wave_index]
    adapter = next((item for item in ADAPTERS if item.id == backend), None)
    if (
        adapter is None
        or capability["reason_codes"]
        or capability["build_digest"] is None
        or (backend == "llama.cpp" and Path(model_path).suffix.lower() != ".gguf")
    ):
        raise OcError(R.RUNTIME_LAUNCH_INVALID, "the wave lacks a supported local launch target")
    launch = adapter.plan_launch(
        model_path,
        context_tokens=wave["slot_tokens"],
        sessions=len(wave["jobs"]),
        port=port,
        accelerator=target,
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "plan_digest": plan["plan_digest"],
        "artifact_digest": capability["artifact_digest"],
        "build_digest": capability["build_digest"],
        "wave_index": wave_index,
        "target": target.value,
        "argv": list(launch.argv),
        "environment": dict(launch.env),
        "review_checks": [
            "verify held artifact files and the backend build against their recorded digests",
            "confirm process-level network isolation and the allowed local model path",
            *launch.after_start,
        ],
        "authorizes_execution": False,
    }
