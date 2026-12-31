"""Small invented metadata records. There are no model files in this bundle."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from oc.core.canonical import digest_bytes, pretty
from oc.runtime.artifacts import check_record
from oc_testing import FIXTURES, write_tree

ROOT = FIXTURES / "runtime" / "scheduling"
NOW = "2026-03-03T00:00:00Z"


def artifact(fmt: str = "gguf", method: str = "q4_k_m", bits: int = 4) -> dict[str, Any]:
    extension = "gguf" if fmt == "gguf" else "safetensors"
    names = (f"model.{extension}", "tokenizer.json", "template.jinja", "LICENSE")
    return {
        "schema_version": "1.0",
        "card_id": "invented-model",
        "format": fmt,
        "source": {
            "repository": "synthetic/invented-model",
            "revision": "a" * 40,
            "model_card_digest": digest_bytes(b"invented model description"),
        },
        "tokenizer": {"revision": "b" * 40, "files": ["tokenizer.json"]},
        "template": {"path": "template.jinja"},
        "license": {"id": "fixture", "path": "LICENSE"},
        "quantization": {"method": method, "bits": bits},
        "files": [
            {"path": name, "digest": digest_bytes(name.encode()), "size": len(name)}
            for name in names
        ],
    }


def capability(record: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "artifact_digest": check_record(record),
        "backend": "llama.cpp",
        "accelerator": "cpu",
        "pool_id": "invented-cpu",
        "build_digest": digest_bytes(b"invented binary build"),
        "present": True,
        "available_bytes": 6_000_000_000,
        "context_tokens": 32768,
        "max_output_tokens": 4096,
        "max_sessions": 2,
        "max_batch_tokens": 32768,
        "recorded_at": "2026-03-01T00:00:00Z",
        "valid_until": "2026-04-01T00:00:00Z",
        "modalities": ["text"],
        "features": ["citations", "code", "tool_use"],
        "layout": {
            "parameter_count": 8_000_000_000,
            "layers": 32,
            "kv_heads": 8,
            "head_dimension": 128,
            "kv_bits": 16,
            "kv_block_tokens": 32,
            "weight_overhead_bytes": 100_000_000,
            "shared_workspace_bytes": 200_000_000,
            "session_workspace_bytes": 50_000_000,
        },
    } | overrides


def job(name: str, workload: str = "scientific_explanation", **overrides: Any) -> dict[str, Any]:
    return {
        "job_id": name,
        "workload": workload,
        "input_tokens": 4096,
        "output_tokens": 512,
        "modalities": ["text"],
        "features": [],
    } | overrides


def request(*jobs: dict[str, Any]) -> dict[str, Any]:
    return {"schema_version": "1.0", "as_of": NOW, "jobs": list(jobs)}


def protocol() -> dict[str, str]:
    return {
        "schema_version": "1.0",
        "backend": "llama.cpp",
        "accelerator": "cpu",
        **{
            f"{item}_digest": digest_bytes(f"invented {item}".encode())
            for item in ("runtime_build", "machine", "corpus", "evaluation", "criteria")
        },
    }


def documents() -> dict[str, Any]:
    model = artifact()
    return {
        "artifact.json": model,
        "baseline.json": artifact(method="f16", bits=16),
        "capability.json": capability(model),
        "protocol.json": protocol(),
        "request.json": request(
            job("explain-a"),
            job("explain-b", input_tokens=1024),
            job("math-a", "mathematical_reasoning", output_tokens=256),
            job("retrieve-a", "document_retrieval", output_tokens=0),
            job("code-a", "code_reasoning", input_tokens=32768),
        ),
    }


if __name__ == "__main__":
    write_tree(ROOT, {name: pretty(data).encode() for name, data in documents().items()})
