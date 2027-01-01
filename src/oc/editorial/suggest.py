"""Help for an editor: related pieces, sources, reading and glossary questions.

Suggestions name addresses only. They never enter the draft, and none of them
completes a stage.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from oc.bibliography.library import fold
from oc.core.canonical import digest_object
from oc.core.contracts import parse_time
from oc.core.schema import validate
from oc.editorial.checks import Draft, data
from oc.engineering.scan import front_matter
from oc.engineering.yamlish import strings
from oc.index.site import Page, SiteIndex

_TERM = re.compile(r"<dfn\b[^>]*data-term=[\"']([^\"']+)[\"'][^>]*>(.*?)</dfn>", re.DOTALL)
_PAPER = re.compile(r"/papers/([a-z0-9-]+)/?")
_COMMON = frozenset(
    "a an and are as at be by can do does for from how in is it of on or that the their to "
    "was what when where which who why with".split()
)
_WEIGHT = {"paper": 3, "term": 2, "tag": 1}


@dataclass(frozen=True, slots=True)
class Topic:
    title: frozenset[str]
    marks: frozenset[tuple[str, str]]


class _Terms:
    """Finds glossary terms by any of their names. Three mentions make a subject."""

    def __init__(self, index: SiteIndex) -> None:
        slugs: dict[str, set[str]] = defaultdict(set)
        for slug, names in _names(index).items():
            for name in names:
                slugs[name].add(slug)
        self._slug = {
            name: next(iter(owners)) for name, owners in slugs.items() if len(owners) == 1
        }
        names_ = sorted(filter(None, self._slug), key=lambda n: (-len(n), n))
        self._find = (
            re.compile(rf"\b(?:{'|'.join(map(re.escape, names_))})s?\b") if names_ else None
        )

    def subjects(self, text: str) -> set[str]:
        if self._find is None:
            return set()
        found = Counter(m.removesuffix("s") if m not in self._slug else m
                        for m in self._find.findall(fold(text)))  # fmt: skip
        total: Counter[str] = Counter()
        for name, count in found.items():
            total[self._slug.get(name, "")] += count
        return {slug for slug, count in total.items() if slug and count >= 3}


def _names(index: SiteIndex) -> dict[str, set[str]]:
    names = {}
    for slug, entry in data(index, "_data/glossary.yml").items():
        display = entry.get("display")
        shown = (display.text() if display else None) or slug
        names[slug] = {fold(n) for n in (slug, shown, *strings(entry.get("aliases")))}
    return names


def _topic(text: str, terms: _Terms) -> Topic:
    front = front_matter(text)
    title = front.get("title") if front else None
    words = frozenset(fold((title.text() if title else None) or "").split()) - _COMMON
    marks = {("tag", tag) for tag in strings(front.get("tags") if front else None)}
    marks |= {("term", m[1]) for m in _TERM.finditer(text)}
    marks |= {("term", slug) for slug in terms.subjects(text)}
    marks |= {("paper", name) for name in _PAPER.findall(text)}
    return Topic(words, frozenset(marks))


def glossary(terms: Iterable[tuple[str, str]], index: SiteIndex) -> list[dict[str, str]]:
    """Unknown terms, other wordings, and names that two entries claim."""
    names = _names(index)
    owners: dict[str, set[str]] = defaultdict(set)
    for slug, own in names.items():
        for name in own:
            owners[name].add(slug)
    found = []
    for slug, shown in sorted(set(terms)):
        word = fold(re.sub(r"<[^>]+>", "", shown))
        if slug not in names:
            found.append({"kind": "unknown_term", "term": slug, "other": ""})
        elif word not in names[slug] and word.removesuffix("s") not in names[slug]:
            others = ", ".join(sorted(owners.get(word, set())))
            kind = "names_another_term" if others else "other_wording"
            found.append({"kind": kind, "term": slug, "other": others})
    for _, slugs in sorted(owners.items()):
        if len(slugs) > 1:
            first, *others_ = sorted(slugs)
            found.append({"kind": "name_shared", "term": first, "other": ", ".join(others_)})
    return found


def _lists(index: SiteIndex, related: Mapping[str, Page], as_of: str) -> list[dict[str, Any]]:
    """Reading lists and series that already hold a related piece."""
    found = []
    for page in index.collection("lists"):
        front = front_matter(index.read(page.path).decode("utf-8"))
        entries = front.get("entries") if front else None
        slugs = [s for node in (entries.nodes() if entries else [])
                 if (n := node.get("slug")) and (s := n.text())]  # fmt: skip
        if page.visible(as_of) and (near := [s for s in slugs if s in related]):
            found.append({"path": page.path, "near": near})
    series: dict[str, list[str]] = defaultdict(list)
    for slug, page in related.items():
        if name := index.value(page.path, "series")[0]:
            series[name].append(slug)
    pages = {p.slug: p for p in index.collection("series")}
    found += [
        {"path": pages[s].path, "near": sorted(n)}
        for s, n in series.items()
        if s in pages and pages[s].visible(as_of)
    ]
    return sorted(found, key=lambda f: str(f["path"]))


def suggest(draft: Draft, slug: str, as_of: str, limit: int = 8) -> dict[str, Any]:
    """Only pages a reader can see now are named as related coverage."""
    index = draft.index
    terms = _Terms(index)
    own = _topic(draft.text, terms)
    topics = {p: _topic(index.read(p.path).decode("utf-8"), terms)
              for p in index.collection("posts") if p.slug != slug}  # fmt: skip
    scored = []
    duplicates = []
    for page, topic in topics.items():
        shared = own.marks & topic.marks
        union = own.title | topic.title
        alike = len(own.title & topic.title) * 100 // len(union) if union else 0
        if alike >= 60:
            duplicates.append({"path": page.path, "title_overlap_percent": alike,
                               "published": page.visible(as_of)})  # fmt: skip
        score = sum(_WEIGHT[kind] for kind, _ in shared)
        if score >= 2 and page.visible(as_of):
            scored.append((-score, page.slug, page, sorted(shared)))
    scored.sort(key=lambda s: s[:2])
    related = {slug: page for _, slug, page, _ in scored[:limit]}
    papers: dict[str, list[str]] = defaultdict(list)
    held = {n for kind, n in own.marks if kind == "paper"}
    known = {p.slug for p in index.collection("papers") if p.visible(as_of)}
    for slug_, page in related.items():
        for kind, name in sorted(topics[page].marks):
            if kind == "paper" and name in known - held:
                papers[name].append(slug_)
    ranked = sorted(papers.items(), key=lambda p: (-len(p[1]), p[0]))
    return {
        "related": [{"path": page.path, "shared": [f"{k}:{n}" for k, n in shared]}
                    for _, _, page, shared in scored[:limit]],
        "possible_duplicates": sorted(duplicates, key=lambda d: str(d["path"])),
        "sources": [{"paper": name, "cited_by": by}
                    for name, by in ranked[:limit]],
        "reading": _lists(index, related, as_of),
        "glossary": glossary(((m[1], m[2]) for m in _TERM.finditer(draft.text)), index),
    }  # fmt: skip


def literature_leads(matrix: Any, as_of: str) -> dict[str, Any]:
    """References from a supplied search matrix. No evidence excerpts or authority follow it."""
    validate(matrix, "v1/literature/matrix.schema.json")
    current = parse_time(matrix["as_of"]) == parse_time(as_of)
    return {
        "matrix_digest": digest_object("editorial.literature", matrix),
        "status": "recorded" if current else "stale",
        "works": [
            {"work": row["work"], "rank": row["rank"],
             "unread_versions": sorted({v["version"] for v in row["versions"] if not v["read"]}),
             "gaps": sorted(set(row["gaps"]))}
            for row in matrix["rows"]
        ] if current else [],
    }  # fmt: skip
