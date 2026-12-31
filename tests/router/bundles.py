"""Synthetic models, reviews and route bundles. None of these models exists.

Run `python tests/router/bundles.py` to rewrite the committed fixtures.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import oc_testing
from core import bundles as core_bundles
from oc.core.canonical import digest_bytes, digest_object, pretty
from oc.core.interfaces import HumanDecision
from oc.router.registry import DECISION_TYPE, qualification_subject

AS_OF = core_bundles.AS_OF
LATER = "2026-07-01T00:00:00Z"
GIB = 2**30


def card(card_id: str = "fake-local", **changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "schema_version": "1.0",
        "card_id": card_id,
        "kind": "generate",
        "hosting": "local",
        "runtime": "fake",
        "family": "synthetic-a",
        "artifact": {
            "repository": f"synthetic/{card_id}",
            "revision": "0" * 40,
            "digest": digest_bytes(card_id.encode()),
        },
        "license": {"id": "synthetic-license", "text_digest": digest_bytes(b"licence")},
        "quantization": {"method": "none", "bits": 16},
        "context_tokens": 8192,
        "max_output_tokens": 1024,
        "input_modalities": ["text"],
        "capabilities": ["citations", "code"],
        "memory_bytes": {"value": 4 * GIB, "basis": "ESTIMATED"},
        "p95_latency_ms": {"value": 500, "basis": "ESTIMATED"},
        "cost": {
            "input_microusd_per_million_tokens": 0,
            "output_microusd_per_million_tokens": 0,
        },
        "allowed_sensitivity": ["public", "internal"],
        "qualifications": [],
        "state": "active",
        "valid_until": LATER,
    } | changes
    data["qualifications"] = changes.get("qualifications", [qualification()])
    for item in data["qualifications"]:
        item["decision_digest"] = digest_object("synthetic_decision", [card_id, item["role"]])
    return data


def qualification(**changes: Any) -> dict[str, Any]:
    return {
        "role": "literature",
        "operations": ["literature.summarize"],
        "max_complexity": "medium",
        "evaluation_digest": digest_bytes(b"synthetic evaluation"),
        "decision_digest": "",
        "expires": LATER,
    } | changes


def hosted_card(**changes: Any) -> dict[str, Any]:
    return card(
        "fake-hosted",
        hosting="hosted",
        runtime="hosted-api",
        family="synthetic-b",
        cost={
            "input_microusd_per_million_tokens": 1_000_000,
            "output_microusd_per_million_tokens": 5_000_000,
        },
        **changes,
    )


class Reviews:
    """A review registry holding exactly the decisions it was given."""

    def __init__(self, decisions: Sequence[HumanDecision] = ()) -> None:
        self.held = list(decisions)

    def decisions(self, subject_digest: str, as_of: str) -> Sequence[HumanDecision]:
        return [item for item in self.held if item.subject_digest == subject_digest]

    def qualify(self, *cards: dict[str, Any]) -> Reviews:
        for data in cards:
            for item in data["qualifications"]:
                self.held.append(
                    human_decision(
                        qualification_subject(data, item), DECISION_TYPE, item["decision_digest"]
                    )
                )
        return self


def human_decision(subject: str, kind: str, receipt: str, **changes: Any) -> HumanDecision:
    values: dict[str, Any] = {
        "receipt_digest": receipt,
        "subject_digest": subject,
        "decision_type": kind,
        "role": "verifier" if kind == DECISION_TYPE else "release_owner",
        "identity_ref": "synthetic-person",
        "decided_at": "2026-01-01T00:00:00Z",
        "expires": LATER,
    }
    return HumanDecision(**(values | changes))


def request(**changes: Any) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "operation": "literature.summarize",
        "complexity": "low",
        "input_tokens": 1000,
        "output_tokens": 200,
        "modalities": ["text"],
        "required_capabilities": [],
        "exclude_families": [],
        "hosted_permission": None,
    } | changes


def environment(**changes: Any) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "offline": True,
        "runtimes": ["fake"],
        "available_memory_bytes": 8 * GIB,
        "installed_cards": ["fake-local", "fake-small"],
    } | changes


def registry(*cards: dict[str, Any]) -> dict[str, Any]:
    return {"schema_version": "1.0", "cards": list(cards)}


def committed() -> dict[str, dict[str, bytes]]:
    base = core_bundles.build(core_bundles.documents())

    def bundle(route_request: dict[str, Any]) -> dict[str, bytes]:
        parts = {
            "request.json": route_request,
            "environment.json": environment(),
            "registry.json": registry(card()),
        }
        files = {name: pretty(value).encode() for name, value in parts.items()}
        return files | {name: base[name] for name in ("task.json", "policy.json")}

    return {
        # The model on the card claims a qualification, but an exact tool answers.
        "exact": bundle(request(operation="claim.explain")),
        # Only a person may do this, whatever a card claims.
        "human-only": bundle(request(operation="claim.approve")),
    }


if __name__ == "__main__":
    for name, files in committed().items():
        oc_testing.write_tree(oc_testing.FIXTURES / "router" / name, files)
