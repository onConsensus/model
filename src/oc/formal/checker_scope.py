"""Bind a normalized checker capture to its reported artifact and claim scope."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from oc.core.canonical import digest_object, loads
from oc.core.contracts import SourceRef, check_version
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.formal.reasons import FormalReason as Code

CAPTURE = "v1/formal/checker_capture.schema.json"


def bounds_digest(bounds: Sequence[Mapping[str, str]]) -> str:
    return digest_object("formal.checker_bounds", sorted(bounds, key=lambda row: row["name"]))


def valid_binding(record: Mapping[str, Any]) -> bool:
    scope = record.get("scope")
    if scope is None:
        return True
    bounds = record["bounds"]
    artifact = record.get("artifact")
    if (
        artifact is None
        or artifact["digest"] != scope["artifact_digest"]
        or len({row["name"] for row in bounds}) != len(bounds)
        or bounds_digest(bounds) != scope["bounds_digest"]
    ):
        return False
    mode = scope["mode"]
    if (mode == "PROOF") != (record["kind"] == "PROOF_CHECK"):
        return False
    if mode == "SIMULATION" and record["exhaustive"] is not False:
        return False
    if mode == "EXHAUSTIVE" and record["outcome"] == "PASSED" and record["exhaustive"] is not True:
        return False
    witness = record["witness"]
    if witness is not None and ("states" in witness or "loop_from" in witness):
        states = witness.get("states")
        if (
            not states
            or witness["size"] != len(states)
            or witness.get("loop_from", 0) >= len(states)
        ):
            return False
    return True


def matches_claim(
    record: Mapping[str, Any],
    digest: str,
    covers: Sequence[str],
) -> bool:
    scope = record.get("scope")
    if scope is None:
        return True
    source = record.get("source")
    return (
        source is not None
        and {"repository", "revision"} <= source.keys()
        and valid_binding(record)
        and scope["statement_digest"] == digest
        and set(scope["covers"]) == set(covers)
    )


def capture_fields(data: bytes, source: SourceRef, checker: str) -> dict[str, Any]:
    parsed = loads(data)
    check_version(parsed)
    validate(parsed, CAPTURE)
    artifact = SourceRef.from_dict(parsed["artifact"])
    if (
        artifact.project != source.project
        or artifact.sensitivity != "public"
        or artifact.digest == source.digest
    ):
        raise OcError(Code.FORMAL_RECORD_SCOPE_MISMATCH, "capture needs a distinct public artifact")
    fields = {k: v for k, v in parsed.items() if k != "schema_version"}
    fields |= {
        "artifact": artifact.to_dict(),
        "kind": "PROOF_CHECK" if checker == "Lean" else "MODEL_CHECK",
        "checker": checker,
    }
    if not valid_binding(fields):
        raise OcError(
            Code.FORMAL_RECORD_SCOPE_MISMATCH, "capture scope or witness disagrees with the record"
        )
    return fields
