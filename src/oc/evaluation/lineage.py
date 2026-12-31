"""Keep related cases in one split and find leaks between splits.

Two cases are related if they share a study, a source family, a template
family, a source or an ancestor. A held-out case that is related to development,
retrieval or training material measures memory, not ability.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import SCHEMA_VERSION, SourceRef, parse_time
from oc.core.errors import OcError
from oc.core.interfaces import RightsResult
from oc.evaluation.reasons import EvaluationReason as R
from oc.evaluation.stats import MILLION
from oc.evaluation.suite import Suite, load_document, permission, sealed

HELD_OUT = frozenset({"qualification", "reserve"})
NEAR_DUPLICATE_PPM = 500_000
_WORDS = 5  # words per shingle


def _normalized(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKC", text).casefold()
    # Numbers are what a template varies, so they do not make a prompt new.
    return re.findall(r"\w+", re.sub(r"\d+", "0", folded))


def shingles(texts: Iterable[str]) -> list[str]:
    found: set[str] = set()
    for text in texts:
        words = _normalized(text)
        for start in range(max(1, len(words) - _WORDS + 1)):
            if words:
                window = " ".join(words[start : start + _WORDS])
                found.add(hashlib.sha256(window.encode()).hexdigest()[:16])
    return sorted(found)


def suite_lineage(suite: Suite) -> dict[str, Any]:
    items = []
    for case in suite:
        lineage = case.data["lineage"]
        texts = [case.data["prompt"]]
        texts += [
            suite.resolver.read(source).decode("utf-8", "replace")
            for source in case.task.source_refs
            if permission(suite, case, source.source_id) is RightsResult.ALLOW
        ]
        items.append(
            {
                "item_id": case.id,
                "split": suite.split,
                **lineage,
                **_source_lineage(case.task.source_refs),
                "content_digest": digest_object("evaluation_prompt", _normalized(texts[0])),
                "shingles": shingles(texts),
            }
        )
    return check_lineage({"schema_version": SCHEMA_VERSION, "items": items})


def _source_lineage(sources: Sequence[SourceRef]) -> dict[str, list[str]]:
    return {
        "source_digests": sorted({source.digest for source in sources}),
        "source_paths": sorted(
            {
                digest_object(
                    "evaluation_source_path", [source.project, source.repository, source.path]
                )
                for source in sources
            }
        ),
        "source_revisions": sorted(
            {
                digest_object(
                    "evaluation_source_revision",
                    [source.project, source.repository, source.revision],
                )
                for source in sources
            }
        ),
    }


def case_clusters(suite: Suite) -> dict[str, str]:
    """The study-level dependence we can detect without opening any source."""
    items = [
        {"item_id": case.id, **case.data["lineage"], **_source_lineage(case.task.source_refs)}
        for case in suite
    ]
    groups = _groups(items, include_revisions=False)
    return {item["item_id"]: group[0]["item_id"] for group in groups for item in group}


def check_lineage(document: Any) -> dict[str, Any]:
    load_document(document, "lineage")
    ids = [item["item_id"] for item in document["items"]]
    if len(set(ids)) != len(ids):
        raise OcError(R.EVALUATION_LINEAGE_INVALID, "an item is listed twice")
    for item in document["items"]:
        parse_time(item["created_at"], "/items/created_at")
    _related(document["items"])
    return dict(document)


def _groups(
    items: Sequence[Mapping[str, Any]], *, include_revisions: bool = True
) -> list[list[Mapping[str, Any]]]:
    """Connected components of related items."""
    leader = list(range(len(items)))

    def find(index: int) -> int:
        while leader[index] != index:
            leader[index] = leader[leader[index]]
            index = leader[index]
        return index

    first: dict[tuple[str, str], int] = {}
    for index, item in enumerate(items):
        links = [
            ("study", item["study"]),
            ("source_family", item["source_family"]),
            ("template_family", item["template_family"]),
            ("item", item["item_id"]),
            *(("source", digest) for digest in item["source_digests"]),
            *(("source_path", path) for path in item.get("source_paths", ())),
        ]
        if include_revisions:
            links += [("source_revision", rev) for rev in item.get("source_revisions", ())]
        if item["parent"] is not None:
            links.append(("item", item["parent"]))
        for link in links:
            leader[find(index)] = find(first.setdefault(link, index))
    grouped: dict[int, list[Mapping[str, Any]]] = defaultdict(list)
    for index, item in enumerate(items):
        grouped[find(index)].append(item)
    return list(grouped.values())


def partition(lineage: Any, shares_ppm: Mapping[str, int], seed: str) -> dict[str, str]:
    """Assign whole groups of related items to splits, before variants are written.

    The assignment depends only on the group's members and the seed. With few
    groups the shares are approximate: a group is never divided to meet them.
    """
    check_lineage(lineage)
    if not shares_ppm or sum(shares_ppm.values()) != MILLION or min(shares_ppm.values()) < 0:
        raise OcError(R.EVALUATION_LINEAGE_INVALID, "the shares must add up to one million")
    assigned: dict[str, str] = {}
    for group in _groups(lineage["items"]):
        ids = sorted(item["item_id"] for item in group)
        digest = digest_object("evaluation_partition", [seed, ids])
        point = int(digest[-16:], 16) * MILLION >> 64
        for split in sorted(shares_ppm):
            point -= shares_ppm[split]
            if point < 0:
                assigned |= dict.fromkeys(ids, split)
                break
    return assigned


def _related(items: Sequence[Mapping[str, Any]]) -> dict[str, set[str]]:
    """Item to its ancestors, including itself and parents that are not listed."""
    parents = {item["item_id"]: item["parent"] for item in items}
    table = {}
    for item_id in parents:
        seen, current = set(), item_id
        while current is not None:
            if current in seen:
                raise OcError(R.EVALUATION_LINEAGE_INVALID, "case ancestry contains a cycle")
            seen.add(current)
            current = parents.get(current)
        table[item_id] = seen
    return table


def _overlap(first: Mapping[str, Any], second: Mapping[str, Any], field: str) -> bool:
    return bool(set(first.get(field, ())) & set(second.get(field, ())))


def contamination(lineages: Sequence[Any], *, near_ppm: int = NEAR_DUPLICATE_PPM) -> dict[str, Any]:
    """Every link between a held-out split and any other split.

    The custodian runs this next to the private lineage file. The report names
    public items only and gives a count of pairs for the rest.
    """
    if not 1 <= near_ppm <= MILLION:
        raise OcError(R.EVALUATION_LINEAGE_INVALID, "near-duplicate threshold is out of range")
    items = [item for document in lineages for item in check_lineage(document)["items"]]
    if len({item["item_id"] for item in items}) != len(items):
        raise OcError(R.EVALUATION_LINEAGE_INVALID, "an item is listed twice")
    ancestors = _related(items)
    grams = {item["item_id"]: frozenset(item["shingles"]) for item in items}

    def near(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
        left, right = grams[a["item_id"]], grams[b["item_id"]]
        both = len(left & right)
        # A long document can hold a whole held-out text and still look different,
        # so the share of the held-out side that is known counts too.
        sizes = [len(left) + len(right) - both]
        sizes += [
            len(own) for item, own in ((a, left), (b, right)) if item["split"] in HELD_OUT
        ]  # fmt: skip
        return both > 0 and both * MILLION >= near_ppm * min(sizes)

    def same(name: str) -> Callable[[Mapping[str, Any], Mapping[str, Any]], bool]:
        return lambda a, b: bool(a[name] == b[name])

    rules: dict[R, Callable[[Mapping[str, Any], Mapping[str, Any]], bool]] = {
        R.EVALUATION_DUPLICATE_PROMPT: same("content_digest"),
        R.EVALUATION_NEAR_DUPLICATE: near,
        R.EVALUATION_SHARED_STUDY: same("study"),
        R.EVALUATION_SHARED_SOURCE_FAMILY: same("source_family"),
        R.EVALUATION_SHARED_TEMPLATE: same("template_family"),
        R.EVALUATION_SHARED_SOURCE: lambda a, b: bool(
            set(a["source_digests"]) & set(b["source_digests"])
        ),
        R.EVALUATION_SHARED_REVISION: lambda a, b: _overlap(a, b, "source_revisions"),
        R.EVALUATION_SHARED_SOURCE_PATH: lambda a, b: _overlap(a, b, "source_paths"),
        R.EVALUATION_SHARED_ANCESTOR: lambda a, b: bool(
            ancestors[a["item_id"]] & ancestors[b["item_id"]]
        ),
    }
    pairs: dict[tuple[str, tuple[str, ...]], int] = defaultdict(int)
    public: dict[tuple[str, tuple[str, ...]], set[str]] = defaultdict(set)

    def record(code: R, *found: Mapping[str, Any]) -> None:
        where = (code.value, tuple(sorted({item["split"] for item in found})))
        pairs[where] += 1
        public[where] |= {item["item_id"] for item in found if item["split"] not in HELD_OUT}

    for position, first in enumerate(items):
        for second in items[position + 1 :]:
            splits = {first["split"], second["split"]}
            if len(splits) == 1:
                # Repeated prompts inside a split inflate its size.
                if first["content_digest"] == second["content_digest"]:
                    record(R.EVALUATION_DUPLICATE_PROMPT, first, second)
                continue
            if not splits & HELD_OUT:
                continue
            for code, holds in rules.items():
                if holds(first, second):
                    record(code, first, second)

    # Held-out cases must be newer than everything the system could learn from.
    seen = [parse_time(item["created_at"]) for item in items if item["split"] not in HELD_OUT]
    if seen:
        for item in items:
            if item["split"] in HELD_OUT and parse_time(item["created_at"]) <= max(seen):
                record(R.EVALUATION_TIME_OVERLAP, item)

    sizes: dict[str, int] = defaultdict(int)
    for item in items:
        sizes[item["split"]] += 1
    findings = [
        {
            "code": code,
            "splits": list(splits),
            "pairs": pairs[code, splits],
            "public_item_ids": sorted(public[code, splits]),
        }
        for code, splits in sorted(pairs)
    ]
    return sealed(
        "contamination",
        {
            "schema_version": SCHEMA_VERSION,
            "lineage_digests": [digest_object("evaluation_lineage", item) for item in lineages],
            "near_duplicate_ppm": near_ppm,
            "splits": dict(sizes),
            "outcome": "CONTAMINATED" if findings else "CLEAN",
            "findings": findings,
        },
    )
