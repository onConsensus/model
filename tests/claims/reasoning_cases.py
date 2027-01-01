"""Invented multistep claim histories. No assertion here represents a real study."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path[0] = str(Path(__file__).resolve().parents[1])
import oc_testing
from claims.graphs import CLAIM_ID, T1, T2, Graph, claim, policy, reviewed, supported
from oc.core.canonical import pretty


def timeline() -> tuple[Graph, dict[str, Any]]:
    graph = supported().claim("intermediate").claim("conclusion")
    graph.link("intermediate", "derived_from", CLAIM_ID).link(
        "conclusion", "derived_from", "intermediate"
    )
    reviews = reviewed(graph, CLAIM_ID, "intermediate", "conclusion")
    graph.evidence("negative", T1, finding="negative", controls="passed")
    graph.link("negative", "contradicts", CLAIM_ID, T1)
    old = graph.digests[CLAIM_ID]
    changed = claim()["assumptions"][0] | {
        "statement": "Clock drift is bounded.",
        "state": "stated",
    }
    graph.claim(at=T2, revision=2, previous_revision=old, assumptions=[changed])
    return graph, reviews.document


def fixture() -> dict[str, bytes]:
    graph, reviews = timeline()
    return {
        name: pretty(data).encode()
        for name, data in {
            "graph.json": graph.document,
            "reviews.json": reviews,
            "policy.json": policy(),
        }.items()
    }


ROOT = oc_testing.FIXTURES / "claims/reasoning"

if __name__ == "__main__":
    oc_testing.write_tree(ROOT, fixture())
