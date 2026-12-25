"""Builds the synthetic claim bundles. Every name and number here is invented.

Run `python tests/core/bundles.py` to rewrite the committed fixtures; a test
fails if they differ from what this file builds.
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import oc_testing
from oc.core.canonical import digest_bytes, digest_object, pretty
from oc.core.paths import line_span

AS_OF = "2026-01-15T12:00:00Z"
NOTES = b"""# Synthetic quorum study

This file is an invented fixture. It describes no real system.
In 40 simulated runs with 5 members and 2 crashed members, all 40 runs
kept one leader per term.
"""
RESULT = b"""{
  "runs": 40,
  "runs_with_one_leader_per_term": 40,
  "synthetic": true
}
"""


def locator(data: bytes, start: int, end: int) -> dict[str, Any]:
    span = line_span(data, start, end)
    return {"start_line": start, "end_line": end, "span_digest": digest_bytes(span)}


def documents() -> dict[str, Any]:
    """The supported bundle as editable parts. Pass the result to `build`."""
    return {
        "files": {"sources/notes.md": NOTES, "sources/result.json": RESULT},
        "claims": {
            "schema_version": "1.0",
            "project": "onconsensus",
            "claims": [
                {
                    "claim_id": "synthetic-one-leader",
                    "statement": "All 40 synthetic runs kept one leader per term.",
                    "state": "active",
                    "valid_until": "2026-07-01T00:00:00Z",
                    "support": [
                        {
                            "basis": "STATED",
                            "source_id": "notes",
                            "locator": locator(NOTES, 4, 5),
                        },
                        {
                            "basis": "MEASURED",
                            "source_id": "result",
                            "locator": locator(RESULT, 2, 3),
                        },
                    ],
                }
            ],
        },
        "policy": {
            "schema_version": "1.0",
            "project": "onconsensus",
            "rules": [
                {
                    "source_id": source_id,
                    "action": "retrieve_local",
                    "result": "ALLOW",
                    "expires": "2027-01-01T00:00:00Z",
                }
                for source_id in ("claims", "notes", "result")
            ],
        },
        "task": {
            "schema_version": "1.0",
            "task_id": "synthetic-supported",
            "project": "onconsensus",
            "actor_role": "operator",
            "purpose": "research_answer",
            "subject": {"kind": "claim", "id": "synthetic-one-leader"},
            "as_of": AS_OF,
            "source_refs": [],
            "policy_revision": "",
            "budget": {
                "max_wall_ms": 1000,
                "max_tokens": 0,
                "max_cost_microusd": 0,
                "max_tool_calls": 1,
            },
            "requested_tools": ["claim.explain"],
        },
    }


def source(source_id: str, kind: str, path: str, data: bytes) -> dict[str, Any]:
    return {
        "source_id": source_id,
        "project": "onconsensus",
        "kind": kind,
        "repository": "onConsensus/synthetic",
        "revision": "fixture:core-v1",
        "path": path,
        "digest": digest_bytes(data),
        "sensitivity": "public",
    }


def build(parts: dict[str, Any]) -> dict[str, bytes]:
    """Bind the parts together with fresh digests and return the bundle's files."""
    claims = pretty(parts["claims"]).encode()
    task = copy.deepcopy(parts["task"])
    task["source_refs"] = [
        source("claims", "claim_record", "claims.json", claims),
        source("notes", "repository_file", "sources/notes.md", parts["files"]["sources/notes.md"]),
        source(
            "result", "evidence_package", "sources/result.json",
            parts["files"]["sources/result.json"],
        ),
    ]  # fmt: skip
    task["policy_revision"] = digest_object("policy_snapshot", parts["policy"])
    return {
        **parts["files"],
        "claims.json": claims,
        "policy.json": pretty(parts["policy"]).encode(),
        "task.json": pretty(task).encode(),
    }


def committed() -> dict[str, dict[str, bytes]]:
    supported = documents()
    stale = documents()
    stale["task"]["task_id"] = "synthetic-stale"
    stale["claims"]["claims"][0]["valid_until"] = "2025-12-31T00:00:00Z"
    disputed = documents()
    disputed["task"]["task_id"] = "synthetic-disputed"
    disputed["claims"]["claims"][0]["state"] = "disputed"
    return {"supported": build(supported), "stale": build(stale), "disputed": build(disputed)}


if __name__ == "__main__":
    for name, files in committed().items():
        oc_testing.write_tree(oc_testing.FIXTURES / "core" / name, files)
