"""Revision-pinned comparisons for recorded mechanism assumptions."""

from __future__ import annotations

from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import check_version
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.systems.catalog import Catalog, compare
from oc.systems.reasons import SystemsReason as R

CONTRACT = "v1/systems/comparison_query.schema.json"
_BLOCKED = {
    "DIFFERENT": R.SYSTEMS_ASSUMPTION_DIFFERS,
    "NOT_COMPARABLE": R.SYSTEMS_ASSUMPTION_NOT_COMPARABLE,
    "UNKNOWN": R.SYSTEMS_ASSUMPTION_UNKNOWN,
}


def assess_comparison(found: Catalog, query: Any) -> dict[str, Any]:
    """Check that the requested facets match at the exact catalog and register revision."""
    check_version(query)
    validate(query, CONTRACT)
    report: dict[str, Any] = {
        "query_digest": digest_object("systems.comparison_query", query),
        "catalog_digest": found.digest,
        "evidence_digest": found.sources.digest,
        "status": "NO_DECISION",
        "reason_codes": [],
        "required_facets": sorted(query["required_facets"]),
        "blocked_facets": {},
        "comparison": None,
    }
    if (query["catalog_digest"], query["evidence_digest"]) != (found.digest, found.sources.digest):
        report["reason_codes"] = [R.SYSTEMS_COMPARISON_REVISION_MISMATCH.value]
        return report

    delta = compare(found, query["left"], query["right"])
    rows = {row["facet"]: row for row in delta["facets"]}
    required = report["required_facets"]
    if not rows.keys() >= set(required):
        raise OcError(
            R.SYSTEMS_REFERENCE_UNKNOWN, "a required facet does not exist in these mechanism cards"
        )
    blocked = {
        name: _BLOCKED[rows[name]["relation"]].value
        for name in required
        if rows[name]["relation"] != "SAME"
    }
    return report | {
        "status": "NO_DECISION" if blocked else "MATCHED",
        "reason_codes": sorted(set(blocked.values())),
        "blocked_facets": blocked,
        "comparison": delta,
    }
