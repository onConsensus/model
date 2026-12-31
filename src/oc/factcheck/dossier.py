"""Conservative technical review of a pinned Markdown draft and recorded evidence."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Protocol

from oc.bibliography.library import fold
from oc.citations.article import read_article
from oc.core.canonical import digest_bytes, digest_object
from oc.core.contracts import SourceRef, parse_time
from oc.core.errors import OcError
from oc.core.paths import line_span
from oc.core.schema import validate
from oc.factcheck.compare import compare
from oc.factcheck.facts import Evidence, numeric_value
from oc.factcheck.plan import Item, effect, factual, live_text, numbers, read_plan, tested

_SECTIONS = re.compile(r"^ {0,3}#{1,6}\s+(.+?)\s*#*\s*$")
_METHODS = {"method", "methods", "methodology", "experimental setup", "study design"}
_RESULTS = {"result", "results", "findings", "experimental results"}
_ABSTRACT = {"abstract", "summary"}
_REQUIRED = {
    "experiment": (("methods", _METHODS), ("results", _RESULTS),
                   ("limitations", {"limitations", "uncertainty"})),
    "theory": (("assumptions", {"assumptions", "model"}),
               ("argument", {"proof", "derivation", "argument"})),
    "review": (("scope", {"scope", "inclusion criteria", "search strategy"}),
               ("synthesis", {"synthesis", "discussion", "related work"}),
               ("limitations", {"limitations", "evidence gaps"})),
}  # fmt: skip
_THEORY = re.compile(r"\b(?:theorem|lemma|proposition|proof|by induction|we prove)\b", re.I)
_EXPERIMENT = re.compile(r"\b(?:measured|observed|trial|trials|experiment|dataset|sampled)\b", re.I)
_INTERPRETATION = re.compile(
    r"\b(?:suggests?|implies|interpret\w*|may explain|consistent with)\b", re.I
)
_SYMBOL = r"(?:\\[a-zA-Z]+|[a-zA-Z](?:_[a-zA-Z0-9]+)?)"
_DEFINITION = re.compile(
    rf"(?:\\\((?P<symbol>{_SYMBOL})\\\)|`(?P<code>{_SYMBOL})`)\s+(?:denotes|means|represents)\s+(?P<meaning>[^.\n]+)"
)
_FIGURE_ID = re.compile(r"""<figure\b[^>]*\sid=["']([\w:.\-]+)["']""", re.I)
_REFERENCE = re.compile(
    r"\b(?P<kind>fig(?:ure)?\.?|table)\s+\[?\#(?P<label>[\w:.\-]*[\w-])"
    r"|\[(?P<link_kind>fig(?:ure)?\.?|table)\s+[^\]\n]+\]\(\#(?P<fragment>[\w:.-]+)\)",
    re.I,
)
_TOPICS = {
    "consensus": r"quorums?|consensus|replication",
    "governance": r"governance|voting|delegation|sortition",
    "cryptography": r"cryptograph\w*|signatures?|commitments?",
    "formal_methods": r"proofs?|theorems?|invariants?|model checking",
    "methodology": r"sampling|randomization|confidence intervals?|preregistration",
    "distributed_systems": r"distributed systems?|server[s]?|network partitions?",
}


@dataclass(frozen=True, slots=True)
class Statement:
    item: Item
    section: str
    kind: str


def _sections(lines: list[str]) -> tuple[dict[int, str], set[str]]:
    current, sections, populated = "body", {}, set()
    for line, text in enumerate(lines, 1):
        if heading := _SECTIONS.match(text):
            current = fold(heading[1])
        elif text.strip() and not text.lstrip().startswith(("[^", "{:")):
            populated.add(current)
            sections[line] = current
    return sections, populated


def _statements(items: tuple[Item, ...], sections: dict[int, str]) -> Iterator[Statement]:
    for item in items:
        section = sections.get(item.start_line)
        if section is None or item.kind != "sentence":
            continue
        if _THEORY.search(item.text):
            kind = "theoretical"
        elif _INTERPRETATION.search(item.text):
            kind = "interpretive"
        elif _EXPERIMENT.search(item.text) or tested(item.text):
            kind = "experimental"
        elif factual(item.text):
            kind = "unclassified"
        else:
            continue
        yield Statement(item, section, kind)


def _chart_findings(chart: dict[str, Any]) -> Iterator[tuple[str, str]]:
    ticks = [Fraction(numeric_value(tick)) for tick in chart["ticks"]]
    values = [Fraction(numeric_value(value)) for value in chart["values"]]
    if any(left >= right for left, right in zip(ticks, ticks[1:], strict=False)):
        yield "FAIL", "FACTCHECK_CHART_TICKS_UNORDERED"
    elif (
        chart["scale"] == "linear"
        and len({right - left for left, right in zip(ticks, ticks[1:], strict=False)}) > 1
    ):
        yield "FAIL", "FACTCHECK_CHART_TICKS_UNEVEN"
    if chart["mark"] == "bar" and (chart["scale"] == "log" or not min(ticks) <= 0 <= max(ticks)):
        yield "UNKNOWN", "FACTCHECK_CHART_BAR_BASELINE_REVIEW"
    if min(values) < min(ticks) or max(values) > max(ticks):
        yield "FAIL", "FACTCHECK_CHART_VALUES_OUTSIDE_AXIS"
    if chart["scale"] == "log" and min(*ticks, *values) <= 0:
        yield "FAIL", "FACTCHECK_CHART_NONPOSITIVE_LOG"
    totals = chart["denominators"]
    if chart["measure"] == "rate" and (
        len(totals) != len(values) or any(t is None for t in totals)
    ):
        yield "UNKNOWN", "FACTCHECK_CHART_DENOMINATOR_UNSTATED"
    if totals and (len(totals) != len(values) or any(t is not None and t <= 0 for t in totals)):
        yield "FAIL", "FACTCHECK_CHART_DENOMINATOR_INVALID"


def dossier(data: bytes, request: Any, evidence: Evidence) -> dict[str, Any]:
    """Build an advisory dossier; an unchecked inference or source remains open."""
    validate(request, "v1/factcheck/dossier_request.schema.json")
    parse_time(evidence.as_of)
    digest = digest_bytes(data)
    valid = request["article"] == digest
    live = live_text(data)
    sections, populated = _sections(live.splitlines())
    plan = read_plan(data)
    statements = list(_statements(plan, sections))
    counts = Counter(s.item.item_id for s in statements)
    by_id = {s.item.item_id: s for s in statements if counts[s.item.item_id] == 1}
    parsed = read_article(live.encode())
    refs = {ref.note for ref in parsed.references if ref.url}
    repeats = {note for note, _ in parsed.repeated}
    findings: list[dict[str, Any]] = []
    comparisons: list[dict[str, Any]] = []

    def add(
        code: str, line: int | None = None, *, outcome: str = "UNKNOWN",
        related: int | None = None, source: dict[str, Any] | None = None,
    ) -> None:  # fmt: skip
        findings.append(
            dict(code=code, line=line, related_line=related, outcome=outcome, source=source)
        )

    checklist = [
        {"item": name, "state": "present" if aliases & populated else "missing"}
        for name, aliases in _REQUIRED[request["article_type"]]
    ]
    for entry in checklist:
        if entry["state"] == "missing":
            add(f"FACTCHECK_SECTION_{entry['item'].upper()}_MISSING")

    for statement in statements:
        item = statement.item
        link = effect(item.text)
        if not (set(item.notes) - repeats) & refs:
            add("FACTCHECK_CITATION_TARGET_MISSING", item.start_line)
        if statement.section in _ABSTRACT and ((link and link[0] == "causal") or tested(item.text)):
            add("FACTCHECK_ABSTRACT_INFERENCE_REVIEW", item.start_line)

    expected_symbols: dict[str, set[str]] = {}
    if valid:
        for declaration in request["symbols"]:
            expected_symbols.setdefault(declaration["symbol"], set()).add(
                fold(declaration["meaning"])
            )
    definitions: dict[str, set[str]] = {}
    for match in _DEFINITION.finditer(live):
        symbol = match["symbol"] or match["code"]
        meaning = fold(match["meaning"])
        known = definitions.setdefault(symbol, set())
        if (known and meaning not in known) or (
            symbol in expected_symbols and meaning not in expected_symbols[symbol]
        ):
            add("FACTCHECK_SYMBOL_DEFINITION_CONFLICT", live.count("\n", 0, match.start()) + 1)
        known.add(meaning)
    for item in plan:
        if item.kind == "equation":
            # A deliberately small notation vocabulary. LaTeX commands need human review.
            operands = set(
                re.findall(r"(?<![a-zA-Z_\\])[a-zA-Z](?:_[a-zA-Z0-9]+)?(?!\w)", item.text)
            )
            if operands - (definitions.keys() | expected_symbols.keys()):
                add("FACTCHECK_SYMBOL_UNDEFINED", item.start_line)

    figures = Counter(_FIGURE_ID.findall(live))
    tables = Counter(i.name.split("/")[0] for i in plan if i.kind == "table_cell"
                     and i.name.endswith("/head/1"))  # fmt: skip
    for match in _REFERENCE.finditer(live):
        kind = match["kind"] or match["link_kind"]
        targets = tables if kind.lower() == "table" else figures
        if targets[match["label"] or match["fragment"]] != 1:
            add("FACTCHECK_VISUAL_REFERENCE_UNRESOLVED", live.count("\n", 0, match.start()) + 1)

    if not valid:
        add("FACTCHECK_DOSSIER_DRAFT_STALE")
    else:
        comparisons = _check_bindings(request, by_id, evidence, add)
        _check_charts(request, plan, tables, evidence, add)
    bound = {b["abstract"] for b in request["bindings"]} if valid else set()
    for s in statements:
        if s.section in _ABSTRACT and s.kind in {"experimental", "unclassified"}:
            if s.item.item_id not in bound:
                add("FACTCHECK_ABSTRACT_RESULT_UNBOUND", s.item.start_line)

    report = {
        "schema_version": "1.0", "article": digest, "as_of": evidence.as_of,
        "policy_revision": evidence.policy_revision,
        "request": digest_object("factcheck.dossier.request", request),
        "article_type": request["article_type"], "checklist": checklist,
        "comparisons": comparisons,
        "coverage": {
            "statements": len(statements),
            "with_reference": sum(bool((set(s.item.notes) - repeats) & refs) for s in statements),
            "topics": [topic for topic, cues in _TOPICS.items()
                       if re.search(rf"\b(?:{cues})\b", live, re.I)],
        },
        "statements": [
            {"id": s.item.item_id, "line": s.item.start_line, "end_line": s.item.end_line,
             "span_digest": digest_bytes(line_span(data, s.item.start_line, s.item.end_line)),
             "section": s.section, "kind": s.kind,
             "reference_count": len((set(s.item.notes) - repeats) & refs)}
            for s in statements
        ],
    }  # fmt: skip
    report["findings"] = sorted(findings, key=lambda f: (f["line"] or 0, f["code"],
                                                        f["related_line"] or 0))  # fmt: skip
    validate(report, "v1/factcheck/dossier.schema.json")
    return report


class _ReportFinding(Protocol):
    def __call__(
        self, code: str, line: int | None = None, *, outcome: str = "UNKNOWN",
        related: int | None = None, source: dict[str, Any] | None = None,
    ) -> None: ...  # fmt: skip


def _check_bindings(
    request: dict[str, Any],
    by_id: dict[str, Statement],
    evidence: Evidence,
    add: _ReportFinding,
) -> list[dict[str, Any]]:
    comparisons: list[dict[str, Any]] = []
    for binding in request["bindings"]:
        abstract = by_id.get(binding["abstract"])
        result = by_id.get(binding["result"])
        if (
            not abstract
            or not result
            or abstract.section not in _ABSTRACT
            or result.section not in _RESULTS
        ):
            add("FACTCHECK_DOSSIER_LOCATOR_UNRESOLVED")
            continue
        first, other = abstract.item.start_line, result.item.start_line
        try:
            fact = evidence.fact(binding["fact"])
        except OcError:
            add("FACTCHECK_DOSSIER_EVIDENCE_UNAVAILABLE", first, related=other)
            continue
        if fact.value is None:
            add("FACTCHECK_DOSSIER_EVIDENCE_UNAVAILABLE", first, related=other)
            continue
        locator = {"revision": fact.source.revision, "path": fact.source.path,
                   "digest": fact.source.digest, "pointer": fact.where}  # fmt: skip
        for statement, counterpart in ((abstract, other), (result, first)):
            checks = compare(statement.item.text, fact)
            outcomes = {check.outcome.value for check in checks}
            outcome = (
                "FAIL" if "FAIL" in outcomes else "UNKNOWN" if "UNKNOWN" in outcomes else "PASS"
            )
            comparisons.append({"id": statement.item.item_id, "compared_to_line": counterpart,
                                "outcome": outcome, "source": locator})  # fmt: skip
            for check in checks:
                if check.code:
                    add(check.code, statement.item.start_line, related=counterpart,
                        outcome=check.outcome.value, source=locator)  # fmt: skip
    return comparisons


def _check_charts(
    request: dict[str, Any],
    plan: tuple[Item, ...],
    tables: Counter[str],
    evidence: Evidence,
    add: _ReportFinding,
) -> None:
    for binding in request["charts"]:
        figures = [i for i in plan if i.kind == "figure" and i.name == binding["asset"]]
        if len(figures) != 1 or tables[binding["table"]] != 1:
            add("FACTCHECK_VISUAL_REFERENCE_UNRESOLVED")
            continue
        line = figures[0].start_line
        ref = SourceRef.from_dict(binding["source"])
        try:
            chart = evidence.json_at(ref, binding["pointer"])
            validate(chart, "v1/factcheck/chart_record.schema.json")
            findings = list(_chart_findings(chart))
        except OcError:
            add("FACTCHECK_DOSSIER_EVIDENCE_UNAVAILABLE", line)
            continue
        source = {"revision": ref.revision, "path": ref.path,
                  "digest": ref.digest, "pointer": binding["pointer"]}  # fmt: skip
        for outcome, code in findings:
            add(code, line, outcome=outcome, source=source)
        _check_table(binding, plan, chart, line, source, add)


def _check_table(
    binding: dict[str, Any],
    plan: tuple[Item, ...],
    chart: dict[str, Any],
    line: int,
    source: dict[str, Any],
    add: _ReportFinding,
) -> None:
    table = binding["table"]
    rows = [i for i in plan if i.kind == "table_cell" and i.name.startswith(table + "/")
            and "/head/" not in i.name]  # fmt: skip
    column = "/" + str(binding["column"])
    cells = [i for i in rows if i.name.endswith(column)]
    if len(cells) != len(chart["values"]):
        add("FACTCHECK_CHART_TABLE_COVERAGE", line, source=source)
        return
    by_name = {i.name: i for i in rows}
    totals = chart["denominators"]
    for row, (cell, value) in enumerate(zip(cells, chart["values"], strict=True)):
        found = numbers(cell.text)
        if len(found) != 1:
            add("FACTCHECK_CHART_TABLE_COVERAGE", line, related=cell.start_line,
                source=source)  # fmt: skip
            continue
        shown = found[0]
        if shown.value != numeric_value(value):
            add("FACTCHECK_CHART_TABLE_VALUE_DIFFERS", line, related=cell.start_line,
                outcome="FAIL", source=source)  # fmt: skip
        if chart["measure"] == "rate" and row < len(totals) and totals[row] is not None:
            reported = {shown.of} if shown.of is not None else set()
            other_column = binding.get("denominator_column")
            if other_column is not None and other_column != binding["column"]:
                other = by_name.get(f"{cell.name.rsplit('/', 1)[0]}/{other_column}")
                if other and len(found := numbers(other.text)) == 1:
                    denominator = found[0]
                    if not denominator.percent and denominator.of is None:
                        reported.add(denominator.value)
            if not reported:
                add("FACTCHECK_CHART_TABLE_DENOMINATOR_UNSTATED", line, related=cell.start_line,
                    source=source)  # fmt: skip
            elif reported != {numeric_value(totals[row])}:
                add("FACTCHECK_CHART_TABLE_DENOMINATOR_DIFFERS", line, related=cell.start_line,
                    outcome="FAIL", source=source)  # fmt: skip
