"""Builds the synthetic traces. Every run here is invented.

Run `python tests/consensus/traces.py` to rewrite the committed files; a test
fails if they differ from what this file builds.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import oc_testing
from consensus.architecture_cases import files as architecture_files
from oc.core.canonical import digest_bytes, pretty

type Event = dict[str, Any]


def members(voters: str, outgoing: str = "", learners: str = "", **weights: int) -> dict[str, Any]:
    return {
        "voters": list(voters),
        "outgoing": list(outgoing),
        "learners": list(learners),
        "weights": weights,
    }


def trace(trace_id: str, profile: str, events: list[Event], **changes: Any) -> dict[str, Any]:
    """Events are numbered in order unless they carry their own time."""
    model = {
        "fault_model": "CRASH",
        "max_faulty": 1,
        "timing": "PARTIAL_SYNCHRONY",
        "initial_configuration": members("abc"),
    } | changes.pop("model", {})
    return {
        "schema_version": "1.0",
        "trace_id": trace_id,
        "profile": profile,
        "provenance": {
            "kind": "SYNTHETIC",
            "implementation": None,
            "implementation_version": None,
            "source": None,
        },
        "model": model,
        "recording": "COMPLETE",
        "events": [{"at": at} | event for at, event in enumerate(events)],
    } | changes


def ev(kind: str, node: str | None = None, **fields: Any) -> Event:
    return {"type": kind} | ({} if node is None else {"node": node}) | fields


def elect(node: str, epoch: int, voters: str) -> list[Event]:
    votes = [ev("vote", v, epoch=epoch, phase="ELECTION", value=node) for v in voters]
    return [*votes, ev("leader", node, epoch=epoch)]


def replicate(leader: str, epoch: int, index: int, value: str, to: str, **more: Any) -> list[Event]:
    return [
        ev("proposed", leader, epoch=epoch, index=index, value=value, **more),
        *(ev("stored", n, index=index, entry_epoch=epoch, value=value) for n in to),
    ]


def commit(node: str, epoch: int, index: int, value: str) -> Event:
    return ev("committed", node, epoch=epoch, index=index, value=value)


def cast(voters: str, value: str, epoch: int = 0, phase: str = "COMMIT") -> list[Event]:
    return [ev("vote", v, epoch=epoch, index=1, phase=phase, value=value) for v in voters]


def link(voters: str, source: int, target: int, value: str | None = None) -> list[Event]:
    return [
        ev(
            "vote", v, epoch=target, phase="LINK", value=value or f"block-{target}",
            source_epoch=source, source_value=f"block-{source}",
        )
        for v in voters
    ]  # fmt: skip


FOUR = {"fault_model": "BYZANTINE", "initial_configuration": members("abcd")}


def transition() -> list[Event]:
    """Three voters become four. The new set commits its own entry."""
    return [
        *elect("a", 1, "ab"),
        *replicate("a", 1, 1, "red", "b"),
        commit("a", 1, 1, "red"),
        *replicate("a", 1, 2, "add-d", "d", configuration=members("abcd")),
        # Two of four is not a majority of the new set. A third copy is needed.
        ev("stored", "b", index=2, entry_epoch=1, value="add-d"),
        commit("a", 1, 2, "add-d"),
        ev("applied", "a", index=1, value="red"),
        ev("applied", "b", index=1, value="red"),
    ]


def prior_term() -> list[Event]:
    """An old entry reaches a majority under a later leader."""
    return [
        *elect("a", 1, "ab"),
        *replicate("a", 1, 1, "red", ""),
        *elect("c", 2, "bc"),
        *replicate("c", 2, 1, "blue", ""),
        *elect("a", 3, "ab"),
        ev("stored", "b", index=1, entry_epoch=1, value="red"),
        commit("a", 3, 1, "red"),
    ]


def documents() -> dict[str, dict[str, Any]]:
    joint = {"fault_model": "CRASH", "initial_configuration": members("abcfg", "abcde")}
    traces = [
        trace("raft-transition", "raft", transition()),
        trace("raft-prior-term", "raft", prior_term()),
        trace(
            "raft-prior-term-carried",
            "raft",
            [*prior_term()[:-1], *replicate("a", 3, 2, "green", "b"), commit("a", 3, 1, "red")],
        ),
        # The new voters all answer. The old set still needs a third member.
        trace(
            "joint-waiting",
            "raft-joint",
            [
                ev("down", "a"), ev("down", "d"), ev("down", "e"),
                *replicate("b", 1, 1, "leave", "cfg"),
                commit("b", 1, 1, "leave"),
            ],
            model=joint,
            recording="PARTIAL",
        ),
        # One member is away, returns late and then completes the majority.
        trace(
            "delayed-return",
            "raft",
            [
                ev("down", "c"), ev("down", "b"),
                *replicate("a", 1, 1, "red", ""),
                ev("recovered", "b"),
                ev("stored", "b", index=1, entry_epoch=1, value="red"),
                commit("a", 1, 1, "red"),
            ],
        ),
        trace(
            "stopped",
            "raft",
            [ev("down", "b"), ev("down", "c"), *replicate("a", 1, 1, "red", "")],
        ),
        trace(
            "partial-view",
            "raft",
            [
                *replicate("a", 1, 1, "red", ""),
                ev("sent", "a", message="m-1", to="b"),
                ev("sent", "a", message="m-2", to="c"),
                ev("received", "b", message="m-1"),
                ev("gap", detail="The recorder restarted."),
                commit("a", 1, 1, "red"),
            ],
            recording="PARTIAL",
        ),
        trace("duplicate-votes", "pbft", cast("abbb", "red"), model=FOUR),
        trace("bft-decision", "tendermint", cast("abc", "red"), model=FOUR),
        trace("pbft-bound-supported", "pbft", cast("abc", "red"), model=FOUR),
        trace("pbft-bound-unsupported", "pbft", cast("abc", "red"), model=FOUR | {"max_faulty": 3}),
        trace("pbft-bound-missing", "pbft", cast("abc", "red"), model=FOUR | {"max_faulty": None}),
        trace(
            "paxos-unsupported-fault-model", "paxos", cast("ab", "red", phase="ACCEPT"),
            model={"fault_model": "BYZANTINE"},
        ),
        trace(
            "raft-unsupported-fault-model", "raft", transition(),
            model={"fault_model": "BYZANTINE"},
        ),
        # b and c vote for both values, which the bound of one does not allow.
        trace(
            "bft-outside-model",
            "tendermint",
            [*cast("abc", "red"), *cast("bcd", "blue")],
            model=FOUR,
        ),
        trace(
            "applied-disagreement",
            "raft",
            [
                *replicate("a", 1, 1, "red", "b"),
                ev("applied", "a", index=1, value="red"),
                ev("applied", "c", index=1, value="blue"),
            ],
        ),
        trace("no-membership", "paxos", cast("ab", "red", phase="ACCEPT"),
              model={"initial_configuration": None, "timing": None}),
        trace(
            "included-only",
            "nakamoto-work",
            [
                ev("included", "a", index=800, value="payment"),
                ev("included", "b", index=800, value="payment"),
                ev("removed", "a", value="payment"),
            ],
            model={"fault_model": "BYZANTINE", "initial_configuration": None},
        ),
        trace(
            "ffg-finality",
            "casper-ffg",
            [
                ev("included", "a", index=40, value="payment"),
                *link("abc", 0, 1),
                *link("abc", 1, 2),
            ],
            model=FOUR,
        ),
        trace(
            "ffg-bound-unsupported", "casper-ffg", [*link("abc", 0, 1), *link("abc", 1, 2)],
            model=FOUR | {"max_faulty": 4},
        ),
    ]  # fmt: skip
    return {document["trace_id"]: document for document in traces}


RECORDING = {
    "engine": "example.org/invented-raft v0.0.1",
    "cases": [
        {
            "frames": [
                {
                    "at": "start",
                    "node_groups": [
                        {
                            "members": "ABCDE", "online": True, "stored_index": 3,
                            "commit_index": 3, "applied_index": 3, "voters": "ABC",
                            "outgoing_voters": "CDE", "learners": "",
                        }
                    ],
                },
                {
                    "at": "later",
                    "node_groups": [
                        {
                            "members": "DE", "online": False, "stored_index": 3,
                            "commit_index": 3, "applied_index": 3, "voters": "ABC",
                            "outgoing_voters": "CDE", "learners": "",
                        },
                        {
                            "members": "ABC", "online": True, "stored_index": 4,
                            "commit_index": 3, "applied_index": 3, "voters": "ABC",
                            "outgoing_voters": "CDE", "learners": "",
                        },
                    ],
                },
            ]
        }
    ],
    "synthetic": "This file imitates the layout of a recorded result. Nothing in it was run.",
}  # fmt: skip


def recording() -> tuple[bytes, dict[str, Any]]:
    data = pretty(RECORDING).encode()
    return data, {
        "source_id": "rec.invented",
        "project": "onconsensus",
        "kind": "evidence_package",
        "repository": "onConsensus/synthetic",
        "revision": "fixture:consensus-v1",
        "path": "recording.json",
        "digest": digest_bytes(data),
        "sensitivity": "public",
    }


def committed() -> dict[str, bytes]:
    data, source = recording()
    files = {f"{name}.json": pretty(document).encode() for name, document in documents().items()}
    return (
        files
        | architecture_files()
        | {
            "recording/recording.json": data,
            "recording/source.json": pretty(source).encode(),
        }
    )


if __name__ == "__main__":
    oc_testing.write_tree(oc_testing.FIXTURES / "consensus", committed())
