"""A read-only evidence matrix for an exact claim revision."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from typing import Any

from oc.claims.graph import ClaimLog, Node
from oc.core.canonical import digest_object
from oc.core.contracts import Outcome, parse_time
from oc.core.errors import OcError
from oc.core.interfaces import ReviewRegistry
from oc.core.schema import validate
from oc.design.cases import check_ledger
from oc.manifest.findings import Finding, Findings
from oc.replication.compare import Label, compare, load, record_digest
from oc.replication.history import standing
from oc.replication.protocol import Doc, protocol_digest, read_protocol
from oc.replication.reasons import ReplicationReason as R

_CATEGORIES = {
    "binding": "record_binding",
    "operator": "operator_conflict",
    "authorization": "authorization",
    "protocol": "comparison_protocol",
    "plan": "protocol_deviation",
    "deviations": "protocol_deviation",
    "evidence": "evidence_provenance",
    "independence": "shared_dependencies",
    "label": "classification",
    "cases": "case_coverage",
    "metrics": "metric_comparison",
    "conclusion": "scientific_uncertainty",
    "ledger": "methodology",
    "statistical_assessments": "methodology",
    "claim": "claim_scope",
    "edition": "edition_scope",
    "review": "human_review",
    "disagreement": "scientific_disagreement",
}


def _scope(
    graph: Any,
    protocol: Doc,
    source: Doc,
    attempt: Doc,
    as_of: str,
    f: Findings,
) -> dict[str, Any]:
    claim_id, digest = protocol["claim_id"], protocol["claim_digest"]
    context: dict[str, Any] = {
        "claim_id": claim_id,
        "claim_digest": digest,
        "current_revision": None,
        "recorded_alerts": [],
        "source_links": [],
        "attempt_links": [],
    }
    if graph is None:
        f.unknown("claim", R.REPLICATION_CONTEXT_MISSING, "claim graph")
        return context
    log = ClaimLog(graph)
    try:
        current = log.current(claim_id, as_of)
        context["current_revision"] = current.digest
        claim = log.revision(claim_id, digest, as_of)
    except OcError:
        f.unknown("claim", R.REPLICATION_CONTEXT_MISSING, "exact claim revision")
        return context
    if (
        current.digest != digest
        or not claim.data["valid_from"] <= as_of < claim.data["valid_until"]
    ):
        f.fail("claim", R.REPLICATION_CONTEXT_STALE, "claim revision")
    alerts = {
        entry.body["state"]
        for node in log.lineage(claim)
        for entry in log.statuses(node, as_of)
        if entry.body["state"] in ("disputed", "retracted")
    }
    context["recorded_alerts"] = sorted(alerts)
    if alerts:
        # A supplied log encodes assertions. Resolving their human authority belongs to #6/#7.
        f.unknown("claim", R.REPLICATION_CLAIM_ALERT, "recorded dispute or retraction")
    links = log.into(claim, as_of, "supports", "contradicts", "disputes")

    def relevant(node: Node, receipt: Doc) -> bool:
        return node.kind == "evidence" and (
            node.data["run_id"],
            node.data["operator_ref"],
            node.data["result_digest"],
        ) == (
            receipt["environment"]["run_id"],
            receipt["operator"]["identity_ref"],
            receipt["result_digest"],
        )

    originals = [link for link in links if relevant(link.source, source)]
    context["source_links"] = [
        {"relation": link.relation, "evidence_digest": link.source.digest} for link in originals
    ]
    context["attempt_links"] = [
        {"relation": link.relation, "evidence_digest": link.source.digest}
        for link in links
        if relevant(link.source, attempt)
    ]
    for original in originals:
        context["attempt_links"].extend(
            {"relation": "reproduces", "evidence_digest": link.source.digest}
            for link in log.into(original.source, as_of, "reproduces")
            if relevant(link.source, attempt)
        )
    if not any(
        link.relation == "supports"
        and link.source.data["controls"] == "passed"
        and link.source.data["valid_until"] > as_of
        and not any(
            event.body["state"] in ("retracted", "disputed")
            for event in log.statuses(link.source, as_of)
        )
        for link in originals
    ):
        f.unknown("claim", R.REPLICATION_CONTEXT_MISSING, "link from the original experiment")
    f.settle("claim")
    return context


def _edition(value: Any, protocol: Doc, source: Doc, as_of: str, f: Findings) -> str | None:
    expected = protocol["edition_digest"]
    if value is None:
        if expected is not None:
            f.unknown("edition", R.REPLICATION_CONTEXT_MISSING, "edition trace")
        return None
    validate(value, "v1/editions/trace.schema.json")
    body = {key: item for key, item in value.items() if key != "trace_digest"}
    selected = value["lineage"]["edition"]
    if selected is None or (
        value["trace_digest"] != digest_object("editions.trace", body)
        or value["edition_digest"] != expected
        or value["study"] != protocol["study"]
        or value["result"]["digest"] != source["result_digest"]
        or selected["run_id"] != source["environment"]["run_id"]
    ):
        f.fail("edition", R.REPLICATION_CONTEXT_MISMATCH, "exact selected edition and run")
    if parse_time(value["as_of"]) > parse_time(as_of) or value["state"] in (
        "superseded",
        "withdrawn",
    ):
        f.fail("edition", R.REPLICATION_CONTEXT_STALE, "edition state or timestamp")
    elif value["verdict"] != Outcome.PASS or value["state"] in (None, "rehearsal"):
        f.unknown("edition", R.REPLICATION_CONTEXT_MISSING, "edition evidence")
    f.settle("edition")
    return str(value["trace_digest"])


def _statistics(value: Any, source: Doc, attempt: Doc, f: Findings) -> dict[str, Any]:
    bindings: dict[str, Any] = {}
    if value is None:
        return bindings
    if not isinstance(value, dict) or set(value) != {"source", "attempt"}:
        f.fail(
            "statistical_assessments",
            R.REPLICATION_CONTEXT_MISMATCH,
            "source and attempt assessments",
        )
        return bindings
    for side, receipt in (("source", source), ("attempt", attempt)):
        report = value[side]
        validate(report, "v1/statistics/assessment.schema.json")
        body = {key: item for key, item in report.items() if key != "assessment_digest"}
        digest = report["assessment_digest"]
        measured = next(
            (item for item in receipt["metrics"] if item["metric"] == report["metric"]), None
        )
        estimate = report["estimate"]
        if (
            digest != digest_object("statistics.assessment", body)
            or digest not in receipt["evidence"]
            or receipt["study"] != report["study"]
            or report["outcome"] != receipt["conclusion"]
            or measured is None
            or measured["unit"] != report["unit"]
            or estimate is not None
            and Decimal(estimate["value"]) != Decimal(measured["value"])
            or report["plan_digest"] != receipt.get("provenance", {}).get("method_digest")
        ):
            f.fail("statistical_assessments", R.REPLICATION_CONTEXT_MISMATCH, side)
        elif report["verdict"] != Outcome.PASS:
            f.unknown("statistical_assessments", R.REPLICATION_CONTEXT_MISSING, side)
        else:
            f.ok("statistical_assessments", side)
            uncertainty = report["uncertainty"]
            bindings[side] = {
                "digest": digest,
                "outcome": report["outcome"],
                "confidence": uncertainty["confidence"],
                "interval": uncertainty["interval"],
            }
    return bindings


def _taxonomy(findings: Findings) -> list[dict[str, Any]]:
    items: dict[str, set[str]] = defaultdict(set)
    for item in findings.items:
        if item.code is not None:
            items[_CATEGORIES[item.check]].add(item.code)
    return [{"category": kind, "codes": sorted(codes)} for kind, codes in sorted(items.items())]


def assess(
    source: Any,
    request: Any,
    attempt: Any,
    authorization: Any = None,
    *,
    protocol: Any,
    as_of: str,
    ledger: Any = None,
    edition: Any = None,
    claim_graph: Any = None,
    assessments: Any = None,
    registry: ReviewRegistry | None = None,
) -> dict[str, Any]:
    """Compute claim implications from supplied records. This issues no claim or approval."""
    cutoff = parse_time(as_of)
    source, request, attempt = (
        load("attempt", source),
        load("request", request),
        load("attempt", attempt),
    )
    if any(parse_time(receipt["completed_at"]) > cutoff for receipt in (source, attempt)):
        raise OcError(R.REPLICATION_REPORT_FUTURE, "the receipts are later than the cutoff")
    rules = read_protocol(protocol)
    report = compare(source, request, attempt, authorization, protocol=rules)
    f = Findings([Finding.from_dict(item) for item in report["findings"]])
    frozen = protocol_digest(rules)
    if ledger is None:
        f.unknown("ledger", R.REPLICATION_CONTEXT_MISSING, "frozen case ledger")
    else:
        validated = check_ledger(ledger)
        if (
            validated["ledger_digest"] != rules["case_ledger_digest"]
            or validated["plan_digest"] != rules["attempt_method_digest"]
            or validated["study"] != rules["study"]
            or validated["count"] != len(validated["cases"])
            or validated["count"] != request["cases"]["planned"]
            or set(attempt["cases"]["missing"]) - {case["case_id"] for case in validated["cases"]}
        ):
            f.fail("ledger", R.REPLICATION_CONTEXT_MISMATCH, "method, cases or ledger")
        f.settle("ledger")
    claim = _scope(claim_graph, rules, source, attempt, as_of, f)
    released = _edition(edition, rules, source, as_of, f)
    statistics = _statistics(assessments, source, attempt, f)
    reviewed, receipts = standing(report, registry, as_of)

    conclusions = report["conclusion"]
    if f.verdict is not Outcome.PASS:
        interpretation = "NO_DECISION"
    elif "INCONCLUSIVE" in (conclusions["source"], conclusions["attempt"]):
        interpretation = "INCONCLUSIVE"
    elif report["outcome"] == "DISAGREES":
        interpretation = "DISPUTED"
    elif report["label"] != Label.INDEPENDENT_REPLICATION:
        interpretation = "COMPUTATIONAL_AGREEMENT"
    elif reviewed == "CONFIRMED_REPLICATION":
        interpretation = "CONCORDANT_REVIEW_RECORDED"
    else:
        interpretation = "CONCORDANT_PENDING_REVIEW"

    if report["outcome"] == "DISAGREES":
        f.unknown(
            "disagreement", R.REPLICATION_SCIENTIFIC_DISAGREEMENT, "comparison", required=False
        )
    if interpretation == "INCONCLUSIVE":
        f.unknown("conclusion", R.REPLICATION_SCIENTIFIC_INCONCLUSIVE, "comparison", required=False)
    if interpretation == "CONCORDANT_PENDING_REVIEW":
        f.unknown("review", R.REPLICATION_HUMAN_REVIEW_NEEDED, "exact report", required=False)
    body = {
        "schema_version": "1.0",
        "as_of": as_of,
        "report": report,
        "protocol_digest": frozen,
        "claim": claim,
        "edition_trace_digest": released,
        "statistical_assessments": statistics,
        "case_matrix": {
            name: {key: value for key, value in item["cases"].items() if key != "ledger_digest"}
            for name, item in (("source", source), ("attempt", attempt))
        },
        "interpretation": interpretation,
        "review_standing": reviewed if f.verdict is Outcome.PASS else "WITHHELD",
        "confirmations": receipts if f.verdict is Outcome.PASS else [],
        "taxonomy": _taxonomy(f),
        "findings": f.to_list(),
        "verdict": f.verdict.value,
    }
    result = body | {"assessment_digest": record_digest("assessment", body)}
    validate(result, "v1/replication/assessment.schema.json")
    return result
