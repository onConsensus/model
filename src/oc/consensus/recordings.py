"""Read-only adapters for two recorded result formats.

Each adapter copies what the file states and nothing else. Neither format
records votes, terms or values, so the traces say that they are partial.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from oc.consensus.reasons import ConsensusReason
from oc.core.canonical import digest_bytes, loads
from oc.core.contracts import SourceRef
from oc.core.errors import OcError, Reason


def _unreadable(detail: str) -> OcError:
    return OcError(ConsensusReason.CONSENSUS_RECORDING_UNREADABLE, detail)


def _document(
    trace_id: str,
    profile: str,
    source: SourceRef,
    implementation: tuple[str, str | None],
    events: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "trace_id": trace_id,
        "profile": profile,
        "provenance": {
            "kind": "RECORDED",
            "implementation": implementation[0],
            "implementation_version": implementation[1],
            "source": {
                "source_id": source.source_id,
                "repository": source.repository,
                "revision": source.revision,
                "digest": source.digest,
                "path": source.path,
            },
        },
        # The files do not state these, so nothing is filled in.
        "model": {
            "fault_model": None,
            "max_faulty": None,
            "timing": None,
            "initial_configuration": None,
        },
        "recording": "PARTIAL",
        "events": events,
    }


def _members(letters: str) -> list[str]:
    return [letter.lower() for letter in letters]


def raft_handover(result: Any, source: SourceRef, case: str) -> dict[str, Any]:
    """`case` is the position of one entry in `cases`."""
    if not case.isdecimal() or int(case) >= len(result["cases"]):
        raise _unreadable("the recording has no such case")
    engine, separator, version = result["engine"].partition(" ")
    if not separator:
        raise _unreadable("the engine has no version")
    events = []
    case_index = int(case)
    for at, frame in enumerate(result["cases"][case_index]["frames"]):
        for group_index, group in enumerate(frame["node_groups"]):
            pointer = f"/cases/{case_index}/frames/{at}/node_groups/{group_index}"
            for node in _members(group["members"]):
                events.append(
                    {
                        "type": "observed",
                        "at": at,
                        "node": node,
                        "source_pointer": pointer,
                        "online": group["online"],
                        "stored_index": group["stored_index"],
                        "commit_index": group["commit_index"],
                        "applied_index": group["applied_index"],
                        "configuration": {
                            "voters": _members(group["voters"]),
                            "outgoing": _members(group["outgoing_voters"]),
                            "learners": _members(group["learners"]),
                            "weights": {},
                        },
                    }
                )
    return _document(f"raft-handover-{case}", "etcd-raft", source, (engine, version), events)


def ffg_example(result: Any, source: SourceRef, case: str) -> dict[str, Any]:
    """`case` names one of the `example_traces`."""
    if case not in result["example_traces"]:
        raise _unreadable("the recording has no such example")
    total = result["validator_count"]
    justified = result["initial_state"]["current_justified"]
    finalized = result["initial_state"]["finalized"]
    events: list[dict[str, Any]] = []
    pointer = case.replace("~", "~0").replace("/", "~1")
    for index, row in enumerate(result["example_traces"][case]):
        at = row["epoch"]
        row_pointer = f"/example_traces/{pointer}/{index}"
        for epoch, name in (
            (at - 1, "previous_target_validators"),
            (at, "current_target_validators"),
        ):
            events.append(
                {
                    "type": "tally",
                    "at": at,
                    "epoch": epoch,
                    "weight": row[name],
                    "total_weight": total,
                    "source_pointer": f"{row_pointer}/{name}",
                }
            )
        if row["current_justified"] != justified:
            justified = row["current_justified"]
            events.append(
                {
                    "type": "justified",
                    "at": at,
                    "epoch": justified,
                    "source_pointer": f"{row_pointer}/current_justified",
                }
            )
        if row["finalized"] != finalized:
            finalized = row["finalized"]
            events.append(
                {
                    "type": "finalized",
                    "at": at,
                    "epoch": finalized,
                    "source_pointer": f"{row_pointer}/finalized",
                }
            )
    # The result names no version, so the trace carries that gap.
    return _document(
        f"ffg-{case.replace('_', '-')}",
        "ethereum-phase0",
        source,
        ("consensus-specs justification routines", None),
        events,
    )


ADAPTERS: Mapping[str, Callable[[Any, SourceRef, str], dict[str, Any]]] = {
    "raft-handover": raft_handover,
    "ffg-finality": ffg_example,
}


def read(adapter: str, data: bytes, source: SourceRef, case: str) -> dict[str, Any]:
    """Convert exactly the bytes that `source` names."""
    if digest_bytes(data) != source.digest:
        raise OcError(Reason.DIGEST_MISMATCH, "the recording differs from its reference")
    try:
        return ADAPTERS[adapter](loads(data), source, case)
    except (KeyError, TypeError, AttributeError, ValueError):
        raise _unreadable("the file does not have the expected layout") from None
