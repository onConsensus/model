"""An invented result and everything made from it.

    source ── claim ── article ── reading list (mention)
       │        ├── cached answer ── index entry
       │        ├── archived answer
       │        └── benchmark case
       └── citation (other lines)

Run `python tests/corrections/chain.py` to rewrite the fixtures.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import oc_testing
from oc.core.canonical import digest_bytes, pretty
from oc.corrections.log import CONFIRMED_BY, event_digest
from oc.review.policy import DECISIONS

FOLDER = oc_testing.FIXTURES / "corrections"
BEFORE, NOW, LATER = "2026-02-01T00:00:00Z", "2026-03-10T00:00:00Z", "2026-06-01T00:00:00Z"


def name(text: str) -> str:
    return digest_bytes(text.encode())


def link(target: str, *lines: int, relation: str = "relies_on") -> dict[str, Any]:
    span = {"start_line": lines[0], "end_line": lines[1]} if lines else None
    return {"digest": name(target), "relation": relation, "span": span}


def node(text: str, kind: str, *links: dict[str, Any], **changes: Any) -> dict[str, Any]:
    return {
        "digest": name(text), "name": text, "kind": kind, "owner": "desk", "public": False,
        "archived": False, "embargo_until": None, "depends_on": list(links),
    } | changes  # fmt: skip


NODES = [
    node("source", "source", owner="library", public=True),
    node("source-2", "source", owner="library", public=True),
    node("claim", "claim", link("source", 10, 12), owner="science"),
    node("citation", "citation", link("source", 40, 41)),
    node("article", "article", link("claim"), public=True),
    node("list", "reading_list", link("article", relation="mentions"), public=True),
    node("answer", "cached_answer", link("claim"), owner="operator"),
    node("index", "index_entry", link("answer"), owner="operator"),
    node("archived", "cached_answer", link("claim"), archived=True),
    node("case", "benchmark", link("claim"), owner="evaluation"),
    node("claim-2", "claim", link("source-2"), owner="science"),
    node("answer-2", "cached_answer", link("claim-2"), owner="operator"),
]


def event(event_id: str, kind: str, target: str, **changes: Any) -> dict[str, Any]:
    return {
        "event_id": event_id, "kind": kind, "target": name(target), "affected": None,
        "reason": "PRIVATE-REASON", "public_note": None, "effective_at": "2026-03-01T00:00:00Z",
        "recorded_at": "2026-03-01T00:00:00Z", "successor": None, "embargo_until": None,
        "receipt": None,
    } | changes  # fmt: skip


def confirm(body: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """The event with its receipt, and the decision behind it."""
    receipt = name("receipt " + str(body["event_id"]))
    kind = CONFIRMED_BY[body["kind"]]
    return body | {"receipt": receipt}, {
        "receipt_digest": receipt, "subject_digest": event_digest(body),
        "decision_type": kind, "role": sorted(DECISIONS[kind].roles)[0],
        "identity_ref": "person-ben", "decided_at": body["recorded_at"], "expires": None,
    }  # fmt: skip


def record(
    *events: dict[str, Any], confirmed: bool = True, nodes: Any = None, completions: Any = ()
) -> dict[str, Any]:
    pairs = [confirm(e) for e in events] if confirmed else [(e, None) for e in events]
    return {
        "schema_version": "1.0", "nodes": NODES if nodes is None else nodes,
        "events": [e for e, _ in pairs], "decisions": [d for _, d in pairs if d],
        "completions": list(completions),
    }  # fmt: skip


CORRECTION = event(
    "fix-1", "correction", "source", successor=name("source-2"), public_note="A number was wrong.",
    affected=[{"start_line": 11, "end_line": 11}],
)  # fmt: skip


def files() -> dict[str, bytes]:
    gone = event("gone-1", "source_withdrawal", "source")
    partial = event("partial-1", "correction", "claim", successor=name("claim-2"),
                    affected=[{"start_line": 11, "end_line": 11}])  # fmt: skip
    nodes = [n | {"depends_on": [link("claim", 40, 41)]} if n["name"] == "answer" else n
             for n in NODES]  # fmt: skip
    return {
        "correction.json": pretty(record(CORRECTION)).encode(),
        "withdrawal-partial.json": pretty(record(gone, partial, nodes=nodes)).encode(),
        "unchanged.json": pretty(record()).encode(),
        "withdrawal-unconfirmed.json": pretty(record(gone, confirmed=False)).encode(),
    }  # fmt: skip


if __name__ == "__main__":
    oc_testing.write_tree(FOLDER, files())
