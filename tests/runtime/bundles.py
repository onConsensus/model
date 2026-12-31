"""Invented capacity candidates and measurements for offline regression tests."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import oc_testing
from oc.core.canonical import digest_bytes, pretty
from oc.runtime.capacity import plan_capacity


def candidates(limit: int | None = 16896) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "recorded_at": "2026-01-01T00:00:00Z",
        "candidates": [
            {
                "candidate_id": "fake",
                "kind": "generate",
                "hosting": "local",
                "repository": "synthetic/fake",
                "claimed_license": None,
                "claimed_context_tokens": limit,
                "claim_source": "invented",
                "verified": False,
            }
        ],
    }


PLAN = plan_capacity(candidates())
CELL = "fake.in4096.s1.warm"


def sample(**changes: Any) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "cell_id": CELL,
        "plan_digest": PLAN["plan_digest"],
        "basis": "MEASURED",
        "artifact_digest": digest_bytes(b"artifact"),
        "machine": "synthetic-machine",
        "outcome": "OK",
        "load_ms": 0,
        "first_token_ms": 100,
        "total_ms": 1000,
        "prompt_tokens": 4096,
        "output_tokens": 50,
        "peak_memory_bytes": 1000,
        "energy_millijoules": None,
        "cost_microusd": 0,
        "quality_passed": True,
    } | changes


def documents() -> dict[str, Any]:
    large = "fake.in16384.s1.warm"
    return {
        "candidates.json": candidates(),
        "synthetic-samples.json": [
            sample(cell_id=large, prompt_tokens=16384, basis="SIMULATED"),
            sample(cell_id=large, prompt_tokens=10),
        ],
    }


if __name__ == "__main__":
    oc_testing.write_tree(
        oc_testing.FIXTURES / "runtime",
        {path: pretty(value).encode() for path, value in documents().items()},
    )
