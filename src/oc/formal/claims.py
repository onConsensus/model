"""Prepares the statements of a dossier for the claim graph (#7).

A bounded check keeps its domain as population, so the graph cannot use it for a
wider claim. Verification records are not exported as evidence: they do not say
who ran the checker, and the graph judges independence by that.
"""

from __future__ import annotations

from typing import Any

from oc.formal.dossier import Dossier, Row
from oc.formal.reasons import FormalReason
from oc.formal.review import review
from oc.systems.evidence import Citation
from oc.systems.graph import Draft, Export, Omitted, cited

NATURE = {
    "CITED_THEOREM": "theorem",
    "CHECKED_INSTANCE": "observation",
    "BOUNDED_OBSERVATION": "observation",
}


def _conditions(dossier: Dossier, name: str, rows: dict[str, Row]) -> list[str]:
    """Stipulated statements that this one is conditional on, directly or not."""
    below = {*rows[name]["conditional_on"], *dossier.inputs(name)}
    return [n for n in dossier.statements if n in below and _stipulated(dossier, n)]


def _stipulated(dossier: Dossier, name: str) -> bool:
    item = dossier.statements[name]
    return item["standing"] == "STIPULATED" and item["role"] in ("ASSUMPTION", "DEFINITION")


def _content(dossier: Dossier, name: str, rows: dict[str, Row]) -> dict[str, Any]:
    item, row, dossier_id = dossier.statements[name], rows[name], dossier.document["dossier_id"]
    supported = row["state"] == "SUPPORTED"
    notes = [f"Declared {row['declared']}, review {row['state']}."]
    if row["reason_codes"]:
        notes.append(f"Reasons: {', '.join(row['reason_codes'])}.")
    if item["quantifiers"]:
        bound = ", ".join(
            f"{q['kind']} {q['symbol_id']} in {q['domain_id']}" for q in item["quantifiers"]
        )
        notes.append(f"Quantifiers: {bound}.")
    domains = [q["domain_id"] for q in item["quantifiers"]]
    population = ".".join([dossier_id, *domains]) if domains else None
    if scope := row.get("typed_scope"):
        # A typed expression's binders are internal to the term. The graph
        # compares populations, so pin the entire interpretation of the term.
        context = scope["context_digest"]
        population = f"formal.context.{context.removeprefix('sha256:')}"
        notes.append(f"Typed context {context}, expression {scope['expression_digest']}.")
    return {
        "nature": NATURE.get(item["standing"], "hypothesis") if supported else "hypothesis",
        "statement": item["text"],
        "subject": {"type": "dossier", "id": dossier_id},
        "predicate": item["predicate"] or name,
        "object": {"type": "boolean", "value": "true", "unit": None},
        "qualifier": " ".join(notes),
        "population_id": population,
        "setting": "formal",
        "denominator": None,
        "assumptions": [
            {
                "assumption_id": given,
                "statement": dossier.statements[given]["text"],
                "state": "violated" if rows[given]["state"] == "REJECTED" else "stated",
            }
            for given in _conditions(dossier, name, rows)
        ],
        "uncertainty": None,
        "sources": cited(dossier.sources, (Citation.from_dict(c) for c in item["citations"])),
    }


def dossier_export(dossier: Dossier) -> Export:
    """Every statement but the stipulated ones, which appear as assumptions."""
    dossier_id = dossier.document["dossier_id"]
    sheet = review(dossier)["sheet"]
    rows = {row["statement_id"]: row for group in sheet.values() for row in group}
    names = [name for name in dossier.order if not _stipulated(dossier, name)]
    drafts = tuple(
        Draft(
            f"formal.{dossier_id}.{name}",
            _content(dossier, name, rows),
            tuple(f"formal.{dossier_id}.{n}" for n in names if n in dossier.inputs(name)),
            FormalReason(rows[name]["reason_codes"][0])
            if rows[name]["state"] in ("REJECTED", "INVALIDATED")
            else None,
        )
        for name in names
    )
    omitted = tuple(
        Omitted(f"formal.{dossier_id}.{name}", FormalReason.FORMAL_OPERATOR_UNKNOWN)
        for name in dossier.evidence
    )
    return Export(drafts, omitted, frozenset({f"dossier/{dossier_id}"}))
