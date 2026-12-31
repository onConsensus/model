"""Static scientific publication relationships and deterministic coverage."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from posixpath import splitext
from typing import TYPE_CHECKING, Any

from oc.bibliography.identifiers import Identifier, parse
from oc.core.errors import OcError
from oc.core.paths import safe_relpath
from oc.core.schema import validate
from oc.index.reasons import IndexReason as R
from oc.index.structure import Block, Declaration

if TYPE_CHECKING:
    from oc.index.site import SiteIndex

_DATA = frozenset(".arrow .csv .json .jsonl .npz .parquet .tsv .txt .yaml .yml".split())
_CODE = frozenset(".c .cpp .go .ipynb .jl .js .mjs .py .r .rb .rs .sh .ts".split())
_RELATIONS = frozenset({"cites", "figure_data", "table_data", "supporting_code", "term"})


def _identifier(value: str) -> Identifier | None:
    try:
        return parse(value)
    except OcError:
        return None


def _papers(index: SiteIndex) -> dict[Identifier, set[str]]:
    records: dict[Identifier, set[str]] = defaultdict(set)
    for path, kind in _documents(index).items():
        if kind != "paper_annotation":
            continue
        for field in ("doi", "arxiv", "paper_url", "pdf_url"):
            for fact in index.facts[path].fields(field):
                if identity := _identifier(fact.value):
                    records[identity].add(path)
    return records


def _documents(index: SiteIndex) -> dict[str, str]:
    return {
        path: "paper_annotation" if page.collection == "papers" else "article"
        for path, page in index.pages.items()
        if page.collection in ("posts", "papers")
        and not any(
            reason in ("draft", "unpublished", "publication_unknown", "collection")
            for reason, _ in page.held
        )
    }


def _declarations(index: SiteIndex, path: str) -> list[Declaration]:
    facts = index.facts[path]
    return [
        *facts.structure.declarations,
        *(
            Declaration(
                fact.relation.removesuffix("_data"),
                fact.detail if re.fullmatch(r"[\w.-]{1,120}", fact.detail) else "",
                fact.value,
                fact.line,
            )
            for fact in facts.found
            if fact.relation in ("figure_data", "table_data", "supporting_code")
        ),
    ]


def _matching(blocks: tuple[Block, ...], declaration: Declaration) -> list[Block]:
    return [
        block
        for block in blocks
        if block.kind == declaration.kind
        and (
            declaration.anchor == f"@{block.start}"
            or (block.anchor and block.anchor == declaration.anchor)
        )
    ]


def _local_file(value: str, kind: str) -> str | None:
    allowed = _CODE if kind == "supporting_code" else _DATA
    if re.search(r"[:%{}?#]", value):
        return None
    try:
        path = safe_relpath(value.removeprefix("/")).as_posix()
    except OcError:
        return None
    return path if splitext(path)[1].lower() in allowed else None


def _bindings(index: SiteIndex, documents: dict[str, str]) -> None:
    groups: dict[tuple[str, str, str], list[tuple[int, str | None]]] = defaultdict(list)
    for path in documents:
        blocks = index.facts[path].structure.blocks
        for declaration in _declarations(index, path):
            kind = declaration.kind
            anchor = ""
            if kind != "supporting_code":
                found = _matching(blocks, declaration)
                if len(found) != 1:
                    _gap(index, path, declaration.line, R.INDEX_SCIENCE_DECLARATION_UNRESOLVED)
                    continue
                anchor = str(found[0].start)
            target = _local_file(declaration.value, kind)
            if target is None:
                _gap(index, path, declaration.line, R.INDEX_SCIENCE_DECLARATION_UNRESOLVED)
            relation = kind if kind == "supporting_code" else f"{kind}_data"
            # Every supporting code entry can name a different file.
            groups[path, relation, anchor or target or ""].append((declaration.line, target))
    regular = {
        index.regular_path(target)
        for group in groups.values()
        for _, target in group
        if target is not None
    }
    sizes = index.tree.blob_sizes(path for path in regular if path is not None)
    for (path, relation, key), group in groups.items():
        ambiguous = len({target for _, target in group}) != 1
        for line, target in group:
            if target is None:
                continue
            actual = index.regular_path(target)
            issue = None
            if ambiguous:
                issue = R.INDEX_REFERENCE_AMBIGUOUS
            elif actual is None:
                issue = R.INDEX_REFERENCE_MISSING
            elif sizes[index.tree.files[actual]] is None:
                issue = R.INDEX_BLOB_UNAVAILABLE
            index._add(path, target, relation, line, issue is None,
                       "" if relation == "supporting_code" else key, issue)  # fmt: skip
            if issue:
                _gap(index, path, line, issue)


def _gap(index: SiteIndex, path: str, line: int, code: R) -> None:
    index.unknowns.add((code.value, f"{path}:{line}"))


def link_science(index: SiteIndex) -> None:
    documents = _documents(index)
    _bindings(index, documents)
    papers = _papers(index)
    for path in documents:
        structure = index.facts[path].structure
        for line in structure.invalid_notes:
            _gap(index, path, line, R.INDEX_CITATION_UNRESOLVED)
        for line in structure.invalid_visuals:
            _gap(index, path, line, R.INDEX_SCIENCE_DECLARATION_UNRESOLVED)
        for line, value in structure.citations:
            if value.startswith("/") and not value.startswith("//"):
                try:
                    page = index.page_at(value)
                except OcError:
                    candidates = set()
                else:
                    candidates = {page.path} if page.collection == "papers" else set()
            else:
                identity = _identifier(value)
                candidates = papers.get(identity, set()) if identity else set()
            if len(candidates) != 1:
                code = R.INDEX_REFERENCE_AMBIGUOUS if candidates else R.INDEX_CITATION_UNRESOLVED
                _gap(index, path, line, code)
            for candidate in sorted(candidates):
                issue = R.INDEX_REFERENCE_AMBIGUOUS if len(candidates) != 1 else None
                index._add(path, candidate, "cites", line, issue is None, issue=issue)


def coverage_report(index: SiteIndex) -> dict[str, Any]:
    """Summarize recognized structure and available static edges at one revision."""
    totals: Counter[str] = Counter()
    rows = []
    for path, kind in _documents(index).items():
        blocks = index.facts[path].structure.blocks
        references = [r for r in index.uses(path) if r.relation in _RELATIONS]
        data = {(r.relation, r.key) for r in references if r.resolved}
        spans = [
            {
                "kind": b.kind,
                "start_line": b.start,
                "end_line": b.end,
                "declared_data": (f"{b.kind}_data", str(b.start)) in data,
            }
            for b in blocks
        ]
        totals[kind] += 1
        for span in spans:
            totals[f"block.{span['kind']}"] += 1
            if span["kind"] in ("figure", "table") and not span["declared_data"]:
                totals["visual.without_resolved_data"] += 1
        for ref in references:
            state = "resolved" if ref.resolved else "unresolved"
            totals[f"reference.{ref.relation}.{state}"] += 1
        rows.append(
            {
                "path": path,
                "blob": index.tree.entries[path].blob,
                "kind": kind,
                "spans": spans,
                "references": [r.to_dict() for r in references],
            }
        )
    result = {
        "schema_version": "1.0",
        "revision": index.revision,
        "documents": rows,
        "totals": dict(sorted(totals.items())),
        "unknowns": index.unknown_list(),
        "coverage": index.coverage(),
    }
    validate(result, "v1/index/science.schema.json")
    return result
