"""Exact answers to "what makes this page?" and "which pages use this source?"."""

from __future__ import annotations

import re
from collections import deque
from typing import Any

from oc.core.errors import OcError
from oc.core.schema import validate
from oc.index.reasons import IndexReason as R
from oc.index.site import Page, Reference, SiteIndex

# What a page is built from. Links and reading lists point elsewhere; they are not ingredients.
_MADE_FROM = frozenset(
    {
        "layout",
        "includes",
        "data",
        "config",
        "member",
        "asset",
        "imports",
        "symlink",
        "figure_data",
        "table_data",
        "supporting_code",
    }
)
# What passes a change on. `written_by` is included because a script can rewrite its output.
_PASSES_ON = _MADE_FROM | {"lists", "entry", "term", "next", "written_by"}


def _entry(index: SiteIndex, page: Page, reference: Reference) -> dict[str, Any] | None:
    """The part of a data file that this page's own key selects."""
    if not (key := _key(index, page, reference.key)):
        return None
    facts = index.facts.get(reference.target)
    span = facts.span(key) if facts else None
    return {"key": key, "start_line": span[0], "end_line": span[1]} if span else None


def _key(index: SiteIndex, page: Page, expression: str) -> str:
    """Resolve a literal, or a name that stands for this page. Anything else stays open."""
    if re.fullmatch(r"[\w.-]+", expression) and "." not in expression and expression[:1] != "_":
        return expression if not expression.endswith("_slug") else page.slug
    if quoted := re.fullmatch(r"""(["'])(.*)\1""", expression):
        return quoted[2]
    if re.fullmatch(r"(page|post|paper|reading|_term_document)\.slug", expression):
        return page.slug
    if expression in ("page.axis_value", "_axis_value"):
        return index.facts[page.path].field("axis_value") or ""
    return ""


def trace_page(index: SiteIndex, address: str) -> dict[str, Any]:
    """A `v1/index/page_trace` document."""
    page = index.page_at(address)
    reached: dict[str, tuple[Reference, ...]] = {page.path: ()}
    listed, unknowns = list[Reference](), set[tuple[str, str]]()
    queue = deque([page.path])
    while queue:
        here = queue.popleft()
        for reference in index.uses(here):
            if reference.relation == "lists":
                listed.append(reference)
            if reference.relation not in _MADE_FROM:
                continue
            if not reference.resolved:
                unknowns.add((index.reference_issue(reference).value, f"{here}:{reference.line}"))
            elif not index.has_file(reference.target) and not reference.target.endswith("/"):
                unknowns.add((R.INDEX_REFERENCE_MISSING.value, f"{here}:{reference.line}"))
            elif reference.target not in reached:
                reached[reference.target] = (*reached[here], reference)
                if reference.relation != "member":
                    queue.append(reference.target)
    unknowns.update(
        (code, path)
        for code, path in index.unknowns
        if path in reached or path.rpartition(":")[0] in reached
    )
    facts = index.facts[page.path]
    own = {name: facts.field(name) for name in ("paper_url", "pdf_url", "doi", "arxiv")}
    result = {
        "schema_version": "1.0",
        "revision": index.revision,
        "page": page.to_dict() | {"annotates": own if page.collection == "papers" else None},
        "sources": [
            {
                "path": path,
                "kind": index.inventory_kind(path) if path in index.tree.entries else "folder",
                "blob": entry.blob if (entry := index.tree.entries.get(path)) else None,
                "origin": index.origin(path),
                "entry": _entry(index, page, via[-1]) if via else None,
                "via": [reference.to_dict() for reference in via],
            }
            for path, via in sorted(reached.items())
        ],
        "lists": [r.to_dict() for r in dict.fromkeys(listed)],
        "related": [
            r.to_dict() for r in index.uses(page.path)
            if r.relation in ("links", "entry", "term", "next", "cites")
        ],
        "proofs": sorted(r.source for r in index.users(page.path) if r.relation == "proves"),
        "unknowns": [{"code": code, "path": path} for code, path in sorted(unknowns)],
    }  # fmt: skip
    validate(result, "v1/index/page_trace.schema.json")
    return result


def trace_source(index: SiteIndex, path: str, line: int | None = None) -> dict[str, Any]:
    """A `v1/index/source_trace` document: every page a change to this source can reach.

    `match` is `entry` when the page selects the very data entry that holds `line`, and
    `file` when the page uses the file but this line may not concern it.
    """
    target = index.regular_path(path)
    if target is None:
        raise OcError(R.INDEX_PATH_UNKNOWN, "no such file at this revision")
    if line is not None:
        index.locate(target, line, line)
    facts = index.facts.get(target)
    keys = [k for k, a, b in facts.keys if a <= line <= b] if facts and line is not None else []
    key = keys[0] if index.inventory_kind(path) == "data" and len(keys) == 1 else None
    reached: dict[str, tuple[bool, tuple[Reference, ...]]] = {path: (True, ())}
    for settled in (True, False):  # certain chains first, then those with one open reference
        queue = deque(reached.items())
        while queue:
            here, (certain, via) = queue.popleft()
            for reference in index.users(here):
                if reference.relation not in _PASSES_ON or reference.source in reached:
                    continue
                if here in index.pages and via and reference.relation != "asset":
                    continue  # another page does not change because this one is redrawn
                if not reference.resolved and settled:
                    continue
                found = (certain and reference.resolved, (*via, reference))
                reached[reference.source] = found
                queue.append((reference.source, found))
    pages = {source: found for source, found in reached.items() if source in index.pages}
    result = {
        "schema_version": "1.0",
        "revision": index.revision,
        "path": path,
        "kind": index.inventory_kind(path),
        "blob": index.tree.entries[path].blob,
        "origin": index.origin(path),
        "line": line,
        "entry": key,
        "pages": [
            {
                "path": source,
                "url": index.pages[source].url,
                "held": index.pages[source].to_dict()["held"],
                "certainty": "certain" if good else "possible",
                "match": _match(index, source, key, via),
                "via": [reference.to_dict() for reference in via],
            }
            for source, (good, via) in sorted(pages.items())
        ],
        "other_users": [
            r.to_dict() for r in index.users(path)
            if r.source not in pages and r.relation in ("mentions", "runs", "tests", "proves")
        ],
    }  # fmt: skip
    validate(result, "v1/index/source_trace.schema.json")
    return result


def _match(index: SiteIndex, source: str, key: str | None, via: tuple[Reference, ...]) -> str:
    if key is None or not via:
        return "file"
    page, first = index.pages[source], via[0]
    direct = {r.key for r in index.uses(source) if r.target == first.target}
    return "entry" if key in direct or _key(index, page, first.key) == key else "file"
