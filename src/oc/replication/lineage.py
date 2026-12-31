"""Trace recorded comparisons to exact receipts and their evidence."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from oc.core.schema import validate
from oc.manifest.findings import Findings
from oc.replication.compare import Doc, load, receipt_links, record_digest
from oc.replication.history import check_report, matches_source
from oc.replication.reasons import ReplicationReason as R

type Node = tuple[str, str]
type Edge = tuple[Node, str, Node]


def _receipt_edges(receipt: Node, links: Doc) -> set[Edge]:
    edges = {(receipt, "cites", ("artifact", digest)) for digest in links["evidence"]}
    for relation, field in (
        ("records_result", "result_digest"),
        ("records_output", "output_digest"),
    ):
        if links[field] is not None:
            edges.add((receipt, relation, ("artifact", links[field])))
    return edges


def _reference(node: Node) -> dict[str, str]:
    return {"kind": node[0], "digest": node[1]}


def lineage(source: Any, reports: Iterable[Any]) -> dict[str, Any]:
    """Keep every comparison, including discrepancies, linked to its recorded evidence."""
    source = load("attempt", source)
    target = record_digest("attempt", source)
    original = ("receipt", target)
    findings = Findings()
    connections = _receipt_edges(original, receipt_links(source))
    comparisons: dict[str, dict[str, Any]] = {}
    for report in sorted(map(check_report, reports), key=lambda item: item["report_digest"]):
        digest = report["report_digest"]
        if not matches_source(report, source, target):
            findings.fail("reports", R.REPLICATION_REPORT_UNRELATED, report["attempt_id"])
            continue
        comparison, attempt = ("report", digest), ("receipt", report["attempt_digest"])
        request = ("request", report["request_digest"])
        connections.update(
            {
                (comparison, "compares_source", original),
                (comparison, "compares_attempt", attempt),
                (comparison, "evaluates_request", request),
                (request, "targets", original),
            }
        )
        authorization = report["authorization_digest"]
        if authorization is not None:
            proof = ("authorization", authorization)
            connections.add((comparison, "cites_authorization", proof))
        if "lineage" in report:
            connections.update(_receipt_edges(attempt, report["lineage"]["attempt"]))
        else:
            findings.unknown("attempt_evidence", R.REPLICATION_LINEAGE_MISSING, digest)
        comparisons[digest] = {
            "report_digest": digest,
            "outcome": report["outcome"],
            "verdict": report["verdict"],
            "conclusion": report["conclusion"],
        }
    findings.settle("reports")
    nodes = {original} | {node for start, _, end in connections for node in (start, end)}
    body = {
        "schema_version": "1.0",
        "study": source["study"],
        "source_digest": target,
        "nodes": [_reference(node) for node in sorted(nodes)],
        "edges": [
            {"from": _reference(start), "relationship": relation, "to": _reference(end)}
            for start, relation, end in sorted(connections)
        ],
        "comparisons": list(comparisons.values()),
        "findings": findings.to_list(),
        "verdict": findings.verdict.value,
    }
    result = body | {"lineage_digest": record_digest("lineage", body)}
    validate(result, "v1/replication/lineage.schema.json")
    return result
