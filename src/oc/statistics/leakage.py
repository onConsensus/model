"""Overlap between development, evaluation and confirmation cases.

Reports carry counts only. A case identifier may point to a person, and a digest
of a short identifier can be reversed by trying them all.
"""

from __future__ import annotations

from itertools import combinations
from typing import Any

from oc.core.canonical import digest_object
from oc.core.schema import validate
from oc.manifest.findings import Findings
from oc.statistics.reasons import StatisticsReason as R

SPLITS = ("development", "evaluation", "confirmation")
_CODES = {
    "id": R.STATISTICS_LEAKAGE_ID,
    "group": R.STATISTICS_LEAKAGE_GROUP,
    "content_digest": R.STATISTICS_LEAKAGE_CONTENT,
}


def leakage(splits: Any) -> dict[str, Any]:
    validate(splits, "v1/statistics/splits.schema.json")
    f, records = Findings(), splits["records"]
    members = {
        name: {
            field: {r[field] for r in records if r["split"] == name and r[field] is not None}
            for field in _CODES
        }
        for name in SPLITS
    }
    sizes = {name: sum(r["split"] == name for r in records) for name in SPLITS}
    if sum(size > 0 for size in sizes.values()) < 2:
        f.unknown("splits", R.STATISTICS_SPLIT_EMPTY, "fewer than two splits have cases")
    if sum(len(members[name]["id"]) for name in SPLITS) != len(records):
        f.fail("splits", R.STATISTICS_DENOMINATOR_MISMATCH, "a split repeats a case")
    if splits["grouped"] and any(r["group"] is None for r in records):
        f.unknown("group", R.STATISTICS_SPLIT_UNKNOWN, "group")
    if any(r["content_digest"] is None for r in records):
        f.unknown("content_digest", R.STATISTICS_SPLIT_UNKNOWN, "content_digest")
    overlaps = []
    for one, other in combinations(SPLITS, 2):
        shared = {field: len(members[one][field] & members[other][field]) for field in _CODES}
        for field, code in _CODES.items():
            if shared[field]:
                f.fail(field, code, f"{one} and {other}")
        overlaps.append(
            {
                "splits": [one, other],
                "ids": shared["id"],
                "groups": shared["group"],
                "contents": shared["content_digest"],
            }
        )
    for check in ("splits", *_CODES):
        f.settle(check)
    report = {
        "schema_version": "1.0",
        "splits_digest": digest_object("statistics.splits", splits),
        "sizes": sizes,
        "overlaps": overlaps,
        "findings": f.to_list(),
        "verdict": f.verdict.value,
    }
    validate(report, "v1/statistics/leakage.schema.json")
    return report
