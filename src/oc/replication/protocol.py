"""Recorded comparison protocols and dependency provenance."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import parse_time
from oc.core.schema import validate
from oc.manifest.findings import Findings
from oc.replication.reasons import ReplicationReason as R

type Doc = Mapping[str, Any]

CRITICAL = frozenset({"analysis", "oracle", "generator", "data_collection", "infrastructure"})


def protocol_digest(protocol: Doc) -> str:
    return digest_object("replication.protocol", dict(protocol))


def read_protocol(document: Any) -> dict[str, Any]:
    validate(document, "v1/replication/protocol.schema.json")
    parse_time(document["frozen_at"], "/frozen_at")
    return dict(document)


def check_protocol(
    source: Doc,
    request: Doc,
    attempt: Doc,
    supplied: Any,
    findings: Findings,
) -> dict[str, Any] | None:
    expected = request.get("protocol_digest")
    if supplied is None:
        if expected is not None:
            findings.unknown("protocol", R.REPLICATION_PROTOCOL_MISSING, "registered comparison")
        return None
    protocol = read_protocol(supplied)
    source_details, attempt_details = source.get("provenance"), attempt.get("provenance")
    for field, equal in (
        ("digest", expected == protocol_digest(protocol)),
        ("study", request["study"] == protocol["study"]),
        ("target", request["target"] == protocol["target"]),
        ("ledger", request["cases"]["ledger_digest"] == protocol["case_ledger_digest"]),
        ("tolerances", request["tolerances"] == protocol["tolerances"]),
        ("time", source["completed_at"] <= protocol["frozen_at"] <= request["frozen_at"]),
    ):
        if not equal:
            findings.fail("protocol", R.REPLICATION_PROTOCOL_CHANGED, field)
    if source_details is None or attempt_details is None:
        findings.unknown(
            "protocol", R.REPLICATION_PROVENANCE_MISSING, "method and execution records"
        )
    else:
        for field, observed in (
            ("source_method_digest", source_details["method_digest"]),
            ("attempt_method_digest", attempt_details["method_digest"]),
            ("implementation_revision", attempt_details["implementation_revision"]),
            ("environment_revision", attempt_details["environment_revision"]),
        ):
            if protocol[field] != observed:
                findings.fail("protocol", R.REPLICATION_PROTOCOL_CHANGED, field)
    if not protocol["allow_exclusions"] and (
        source["cases"]["excluded"] or attempt["cases"]["excluded"]
    ):
        findings.fail("protocol", R.REPLICATION_EXCLUSIONS_UNREGISTERED, "excluded cases")
    if any(
        rule["kind"] == "exact" and Decimal(rule["limit"]) != 0 for rule in protocol["tolerances"]
    ):
        findings.fail("protocol", R.REPLICATION_PROTOCOL_CHANGED, "nonzero exact tolerance")
    findings.settle("protocol")
    return protocol


def _dependencies(receipt: Doc) -> dict[str, set[str]]:
    by_digest: dict[str, set[str]] = defaultdict(set)
    for dependency in receipt.get("provenance", {}).get("dependencies", ()):
        by_digest[dependency["digest"]].add(dependency["kind"])
    return by_digest


def shared_dependencies(source: Doc, attempt: Doc) -> list[dict[str, Any]]:
    """Compare by artifact digest so changing a dependency's label cannot hide reuse."""
    left, right = _dependencies(source), _dependencies(attempt)
    return [
        {
            "digest": digest,
            "source_kinds": sorted(left[digest]),
            "attempt_kinds": sorted(right[digest]),
            "compromises_independence": bool(
                (left[digest] | right[digest]) & (CRITICAL | {"source_output"})
            ),
        }
        for digest in sorted(left.keys() & right.keys())
    ]


def _row(dimension: str, left: Any, right: Any) -> dict[str, Any]:
    state = "UNKNOWN" if left is None or right is None else "SAME" if left == right else "CHANGED"
    return {"dimension": dimension, "source": left, "attempt": right, "state": state}


def differences(source: Doc, attempt: Doc) -> list[dict[str, Any]]:
    """Only recorded identities. A change does not establish cause or independence."""
    original, repeated = source.get("provenance", {}), attempt.get("provenance", {})
    return [
        _row(
            "input_digests",
            sorted(set(source["data"]["inputs"])) or None,
            sorted(set(attempt["data"]["inputs"])) or None,
        ),
        _row(
            "implementation_digest",
            source["implementation"]["digest"],
            attempt["implementation"]["digest"],
        ),
        _row(
            "environment_digest", source["environment"]["digest"], attempt["environment"]["digest"]
        ),
        *(
            _row(name, original.get(name), repeated.get(name))
            for name in ("method_digest", "implementation_revision", "environment_revision")
        ),
    ]
