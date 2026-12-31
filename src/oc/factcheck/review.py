"""Build the queue a fact-checker works through. A machine never closes an item."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from typing import Any

from oc.citations.article import plain
from oc.core.canonical import digest_bytes
from oc.core.contracts import Outcome, SourceRef, check_version
from oc.core.errors import OcError, Reason
from oc.core.paths import line_span
from oc.core.schema import validate
from oc.factcheck.compare import Finding, StatisticalValidator, compare
from oc.factcheck.facts import Evidence, Fact
from oc.factcheck.figures import compare_figure
from oc.factcheck.plan import Item, factual, find, read_plan
from oc.factcheck.reasons import FactcheckReason as R
from oc.factcheck.reasons import severity

_ORDER = {"high": 0, "medium": 1, "low": 2}
_TECHNICAL = {
    R.FACTCHECK_CAUSE_UNSUPPORTED, R.FACTCHECK_QUANTIFIER_STRONGER, R.FACTCHECK_NEGATION,
    R.FACTCHECK_EQUATION, R.FACTCHECK_SOURCES_DISAGREE, R.FACTCHECK_STATISTICS_UNAVAILABLE,
    R.FACTCHECK_STATISTICS_UNSUPPORTED,
    R.FACTCHECK_ASSUMPTION_UNSTATED, R.FACTCHECK_FIGURE_UNREADABLE,
}  # fmt: skip


def _entry(
    item: Item | None, finding: Finding, fact: Fact | None, name: str, article: bytes,
    source: SourceRef | None,
) -> dict[str, Any]:  # fmt: skip
    code = finding.code or ""
    source = fact.source if fact else source
    return {
        "severity": severity(code), "code": code, "question": finding.question,
        "outcome": finding.outcome.value,
        "owner": "technical_reviewer" if code in _TECHNICAL else "fact_checker",
        "observed": {
            "item_id": item.item_id if item else None, "kind": item.kind if item else None,
            "name": item.name if item else name, "start_line": item.start_line if item else None,
            "end_line": item.end_line if item else None, "digest": item.digest if item else None,
            "source_span_digest": digest_bytes(line_span(article, item.start_line, item.end_line))
            if item else None,
            "value": finding.observed,
        },
        "expected": {
            "fact_id": fact.fact_id if fact else None, "where": fact.where if fact else None,
            "source_digest": source.digest if source else None, "value": finding.expected,
            "source_revision": source.revision if source else None,
            "source_path": source.path if source else None,
        },
    }  # fmt: skip


def review(
    data: bytes, document: Any, evidence: Evidence,
    validator: StatisticalValidator | None = None,
) -> dict[str, Any]:  # fmt: skip
    """A `v1/factcheck/queue` document for one article and its recorded evidence."""
    check_version(document)
    validate(document, "v1/factcheck/evidence.schema.json")
    items, article = read_plan(data), plain(data.decode("utf-8"))
    raw = {f["fact_id"]: f for f in document["facts"]}
    if len(raw) != len(document["facts"]):
        raise OcError(Reason.DUPLICATE_ID, "fact_id is repeated")
    queue: list[dict[str, Any]] = []
    passed: list[dict[str, Any]] = []
    bound: set[str] = set()

    def record(
        item: Item | None, found: Iterable[Finding], fact: Fact | None, name: str,
        source: SourceRef | None = None,
    ) -> None:  # fmt: skip
        for finding in found:
            (passed if finding.outcome is Outcome.PASS else queue).append(
                _entry(item, finding, fact, name, data, source)
            )

    def lost(code: str, item: Item | None, name: str, expected: str = "") -> None:
        record(item, [Finding("evidence", Outcome.UNKNOWN, code, expected)], None, name)

    for binding in document["bindings"]:
        anchor = binding["anchor"]
        try:
            item = find(items, anchor)
        except OcError:
            lost(R.FACTCHECK_ANCHOR_LOST, None, anchor["name"])
            continue
        bound.add(item.item_id)
        if binding["reviewed_digest"] not in (None, item.digest):
            lost(R.FACTCHECK_TEXT_CHANGED, item, item.name, binding["reviewed_digest"])
        if not binding["facts"]:
            lost(R.FACTCHECK_EVIDENCE_MISSING, item, item.name)
        table, _, cell = item.name.rpartition("/")
        head = f"{table.rpartition('/')[0]}/head/{cell}"
        header = next((i.text for i in items if i.kind == "table_cell" and i.name == head), "")
        for name in binding["facts"]:
            if name not in raw:
                lost(R.FACTCHECK_EVIDENCE_MISSING, item, item.name, name)
                continue
            try:
                fact = evidence.fact(raw[name])
            except OcError as error:
                lost(str(error.code), item, item.name, name)
                continue
            prose = item.kind != "table_cell"
            record(item, compare(item.text, fact, article=article, header=header, prose=prose,
                                 validator=validator), fact, item.name)  # fmt: skip
    for figure in document["figures"]:
        name = figure["name"]
        try:
            item = find(items, {"kind": "figure", "name": name})
            source = SourceRef.from_dict(figure["source"])
            content = evidence.bytes_of(source)
        except OcError as error:
            missing = error.code == Reason.LOCATOR_INVALID
            lost(R.FACTCHECK_ANCHOR_LOST if missing else str(error.code), None, name)
            continue
        bound.add(item.item_id)
        prefix = f"{figure['data_table']}/"
        cells = {i.text.lower() for i in items
                 if i.kind == "table_cell" and i.name.startswith(prefix)}  # fmt: skip
        if figure["data_table"] and not cells:
            lost(R.FACTCHECK_ANCHOR_LOST, item, figure["data_table"])
        record(item, compare_figure(content, figure, cells), None, name, source)
    for item in items:
        if item.kind == "equation":
            lost(R.FACTCHECK_EQUATION, item, "")
            continue
        if item.item_id in bound:
            continue
        if item.kind == "figure" or factual(item.text):
            lost(R.FACTCHECK_UNBOUND, item, item.name)
    queue.sort(
        key=lambda q: (
            _ORDER[q["severity"]],
            q["observed"]["start_line"] or 0,
            q["code"],
            q["observed"]["name"],
            str(q["expected"]["fact_id"]),
        )
    )
    result = {
        "schema_version": "1.0", "article": digest_bytes(data),
        "counts": {
            "items": dict(Counter(i.kind for i in items)), "bound": len(bound),
            "passed": dict(Counter(p["question"] for p in passed)),
            "severity": {s: sum(q["severity"] == s for q in queue) for s in _ORDER},
        },
        "queue": queue, "passed": passed,
    }  # fmt: skip
    validate(result, "v1/factcheck/queue.schema.json")
    return result
