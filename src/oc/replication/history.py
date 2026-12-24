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
from oc.replication.compare import Label, load, record_digest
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
    if report["verdict"] != "PASS":
        return "INVALID", []
    if report["outcome"] == "DISAGREES":
        return "DISAGREEMENT", []
    if report["label"] != Label.INDEPENDENT_REPLICATION:
        return "NOT_A_REPLICATION", []
    confirmed = sorted(
        decision.receipt_digest
        for decision in (registry.decisions(report["report_digest"], as_of) if registry else ())
        if decision.decision_type == CONFIRMATION
        and decision.subject_digest == report["report_digest"]
        and decision.identity_ref not in report["next_reviewer"]["must_not_be"]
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
        if report["source_digest"] != target:
            f.fail("reports", R.REPLICATION_REPORT_UNRELATED, report["attempt_id"])
            continue
        if report["attempt_digest"] in seen:
            # Counting one attempt twice would make it look like two.
            f.fail("reports", R.REPLICATION_ATTEMPT_REPEATED, report["attempt_id"])
        seen.add(report["attempt_digest"])
        answered.add(report["request_digest"])
        status, confirmations = standing(report, registry, as_of)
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
