"""Every attempt to repeat one result, with the ones that failed."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any

from oc.core.contracts import parse_time
from oc.core.errors import OcError
from oc.core.interfaces import ReviewRegistry
from oc.core.schema import validate
from oc.manifest.findings import Findings
from oc.replication.compare import (
    Label,
    load,
    operator_refs,
    receipt_links,
    record_digest,
    separate_environment,
)
from oc.replication.reasons import ReplicationReason as R

CONFIRMATION = "replication_confirmation"


def check_report(data: Any) -> dict[str, Any]:
    """Refuse a report that was edited after it was made."""
    report = load("report", data)
    body = {name: value for name, value in report.items() if name != "report_digest"}
    if record_digest("report", body) != report["report_digest"]:
        raise OcError(R.REPLICATION_REPORT_ALTERED, "the digest does not match")
    return report


def standing(
    report: Mapping[str, Any], registry: ReviewRegistry | None, as_of: str
) -> tuple[str, list[str]]:
    """What a report may be called, and the human confirmations behind that.

    Only a person's decision about this exact report turns agreement into a
    confirmed replication. Someone who ran either side cannot make it.
    """
    if report["outcome"] == "INCOMPLETE":
        return "INCOMPLETE", []
    if report["verdict"] != "PASS" or report["outcome"] == "NOT_EVALUABLE":
        return "INVALID", []
    if report["outcome"] == "DISAGREES":
        return "DISAGREEMENT", []
    if report["label"] != Label.INDEPENDENT_REPLICATION:
        return "NOT_A_REPLICATION", []
    lineage = report.get("lineage")
    if lineage is None:
        # Older reports cannot establish which account ran the attempt or who controlled its host.
        return "AWAITING_CONFIRMATION", []
    original, attempt = lineage["source"], lineage["attempt"]
    first, other = (item["operator"] for item in (original, attempt))
    if (
        other["kind"] != "human"
        or other["identity_ref"] != other["controller"]
        or (first["kind"] == "human" and first["identity_ref"] != first["controller"])
        or not operator_refs(first).isdisjoint(operator_refs(other))
        or not separate_environment(first, original["environment"], attempt["environment"])
    ):
        return "INVALID", []
    unavailable = (
        operator_refs(first) | operator_refs(other) | set(report["next_reviewer"]["must_not_be"])
    )
    completed = max(parse_time(item["completed_at"]) for item in (original, attempt))
    cutoff = parse_time(as_of)
    confirmed = sorted(
        {
            decision.receipt_digest
            for decision in (registry.decisions(report["report_digest"], as_of) if registry else ())
            if decision.decision_type == CONFIRMATION
            and decision.role == "verifier"
            and decision.subject_digest == report["report_digest"]
            and decision.identity_ref not in unavailable
            and completed <= parse_time(decision.decided_at) <= cutoff
            and (decision.expires is None or cutoff < parse_time(decision.expires))
        }
    )
    return ("CONFIRMED_REPLICATION" if confirmed else "AWAITING_CONFIRMATION"), confirmed


def history(
    source: Any,
    reports: Iterable[Any],
    *,
    as_of: str,
    requests: Iterable[Any] = (),
    registry: ReviewRegistry | None = None,
) -> dict[str, Any]:
    """The source beside every report about it. Nothing is averaged or outvoted."""
    parse_time(as_of, "as_of")
    source = load("attempt", source)
    target, f = record_digest("attempt", source), Findings()
    entries: list[dict[str, Any]] = []
    answered, seen = set[str](), set[str]()
    for report in sorted(map(check_report, reports), key=lambda r: (r["attempt_id"], str(r))):
        if not matches_source(report, source, target):
            f.fail("reports", R.REPLICATION_REPORT_UNRELATED, report["attempt_id"])
            continue
        if report["attempt_digest"] in seen:
            # Counting one attempt twice would make it look like two.
            f.fail("reports", R.REPLICATION_ATTEMPT_REPEATED, report["attempt_id"])
        seen.add(report["attempt_digest"])
        answered.add(report["request_digest"])
        status, confirmations = standing(report, registry, as_of)
        if status == "AWAITING_CONFIRMATION" and "lineage" not in report:
            f.unknown(
                "attempt_evidence",
                R.REPLICATION_LINEAGE_MISSING,
                report["report_digest"],
                required=False,
            )
        entries.append(
            {
                "attempt_id": report["attempt_id"],
                "report_digest": report["report_digest"],
                "label": report["label"],
                "outcome": report["outcome"],
                "verdict": report["verdict"],
                "standing": status,
                "confirmations": confirmations,
            }
        )
    f.settle("reports")
    pending = set[str]()
    for request in requests:
        request = load("request", request)
        digest = record_digest("request", request)
        if request["target"] != target:
            f.fail("requests", R.REPLICATION_REPORT_UNRELATED, request["request_id"])
        elif digest not in answered:
            f.unknown("requests", R.REPLICATION_UNREPORTED, request["request_id"], required=False)
            pending.add(digest)
    f.settle("requests")
    body = {
        "schema_version": "1.0",
        "study": source["study"],
        "source_digest": target,
        "as_of": as_of,
        "entries": entries,
        "unreported_requests": sorted(pending),
        "counts": dict(sorted(Counter(entry["standing"] for entry in entries).items())),
        "findings": f.to_list(),
        "verdict": f.verdict.value,
    }
    result = body | {"history_digest": record_digest("history", body)}
    validate(result, "v1/replication/history.schema.json")
    return result


def matches_source(report: Mapping[str, Any], source: Mapping[str, Any], digest: str) -> bool:
    lineage = report.get("lineage")
    return (
        report["source_digest"] == digest
        and report["study"] == source["study"]
        and (lineage is None or lineage["source"] == receipt_links(source))
    )
