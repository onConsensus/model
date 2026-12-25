"""Explain what the publication's own result bindings cover.

The website's rendered-claim checker stays authoritative: this neither repeats
its verdict nor replaces it. It says which questions a passing binding answers
and which remain for a person.
"""

from __future__ import annotations

import json
import re
from typing import Any

from oc.core.errors import OcError
from oc.core.schema import validate
from oc.factcheck.plan import effect, quantifier, read_plan
from oc.factcheck.reasons import FactcheckReason as R
from oc.index.site import SiteIndex

NEVER_COVERED = ("scope", "inference", "population", "assumption")


def _claims(index: SiteIndex, study: str) -> dict[str, Any]:
    try:
        return dict(json.loads(index.read(f"methodology/{study}/claims.json"), parse_float=str))
    except (OcError, ValueError):
        raise OcError(R.FACTCHECK_EVIDENCE_MISSING, "no readable claims for this study") from None


def coverage(index: SiteIndex, study: str) -> dict[str, Any]:
    """A `v1/factcheck/coverage` document. It names claims and lines, never prose."""
    spec = _claims(index, study)
    slug = spec.get("article_slug")
    pages = [p for p in index.collection("posts") if slug and p.slug == slug]
    items = read_plan(index.read(pages[0].path)) if pages else ()
    used: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        for name in item.bindings:
            prefix, _, claim = name.partition(":")
            if prefix != spec.get("prefix"):
                continue
            words = {"scope": quantifier(item.text), "inference": effect(item.text)}
            used.setdefault(claim, []).append({
                "start_line": item.start_line, "end_line": item.end_line, "kind": item.kind,
                "open": sorted(k for k, v in words.items() if v),
            })  # fmt: skip
    tables: dict[str, set[str]] = {}
    for table, body in spec.get("tables", {}).items():
        for claim in re.findall(r'"claim": "([^"]+)"', json.dumps(body)):
            tables.setdefault(claim, set()).add(table)
    claims = []
    for name, claim in sorted(spec.get("claims", {}).items()):
        template = claim.get("display", {}).get("template", "")
        shown = {"value"}
        if claim.get("unit") and (not template or "{unit}" in template):
            shown.add("unit")
        if claim.get("denominator") and "{denominator}" in template:
            shown.add("denominator")
        if claim.get("rounding", {}).get("mode", "exact") != "exact":
            shown.add("rounding")
        hidden = {k for k in ("unit", "denominator") if claim.get(k)} - shown
        claims.append({
            "claim": name, "type": claim["type"], "field": claim["field"],
            "covers": sorted(shown), "recorded_but_not_shown": sorted(hidden),
            "domain_recorded": bool(claim.get("domain")), "places": used.get(name, []),
            "tables": sorted(tables.get(name, ())), "uses": claim.get("uses", {}),
        })  # fmt: skip
    marked = {(i.start_line, i.end_line) for i in items if i.bindings}
    result = {
        "schema_version": "1.0", "revision": index.revision, "study": study,
        "status": spec.get("status", ""), "article": pages[0].path if pages else None,
        "authoritative_check": "scripts/check_experiment_rendering.py",
        "never_covered": list(NEVER_COVERED), "claims": claims,
        "unmarked_sentences_with_numbers": [
            i.start_line for i in items if i.kind == "sentence"
            and (i.start_line, i.end_line) not in marked and re.search(r"\d", i.text)],
    }  # fmt: skip
    validate(result, "v1/factcheck/coverage.schema.json")
    return result
