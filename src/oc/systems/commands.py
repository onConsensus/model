"""`oc systems ...`"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, REFUSED, USAGE, emit
from oc.core.extensions import Command
from oc.systems.catalog import (
    catalog,
    compare,
    implementation_view,
    load_catalog,
    progress_conclusion,
)
from oc.systems.claims import card_export, claim_record, source_refs
from oc.systems.comparison import assess_comparison
from oc.systems.evidence import Citation, Register, verify
from oc.systems.graph import configure_graph, run_graph
from oc.systems.process import assess, prompts
from oc.systems.tally import count


def _cards(args: argparse.Namespace) -> int:
    found = catalog()
    emit(
        {
            "catalog_version": found.document["catalog_version"],
            "catalog_digest": found.digest,
            "evidence_digest": found.sources.digest,
            "taxonomy": found.document["taxonomy"],
            "cards": [
                {
                    "card_id": card.card_id,
                    "kind": card.kind,
                    "name": card.name,
                    "node_id": card.node_id,
                    "gaps": len(card.gaps),
                }
                for card in found.cards.values()
                if args.kind in (None, card.kind)
            ],
        }
    )
    return OK


def _card(args: argparse.Namespace) -> int:
    found = catalog()
    card = found.card(args.card)
    related = [o for o in found.document["observations"] if card.card_id in o["relates_to"]]
    works = [
        found.sources.works[work_id] | {"section": section}
        for work_id, section in card.work_locators
    ]
    citations = (
        Citation.from_dict(item) for observation in related for item in observation["citations"]
    )
    emit(
        {
            "card": card.to_dict(),
            "observations": related,
            "works": works,
            "sources": found.sources.references((*card.citations(), *citations)),
            "evidence_digest": found.sources.digest,
            "questions": prompts(card),
        }
    )
    return OK


def _compare(args: argparse.Namespace) -> int:
    emit(compare(catalog(), args.left, args.right))
    return OK


def _query(args: argparse.Namespace) -> int:
    found = load_catalog(args.catalog) if args.catalog else catalog()
    result = assess_comparison(found, load_file(args.file))
    emit(result)
    return OK if result["status"] == "MATCHED" else NO_DECISION


def _progress(args: argparse.Namespace) -> int:
    assumed: dict[str, list[str]] = {}
    for item in args.assume:
        name, separator, value = item.partition("=")
        if not separator:
            emit({"error": {"code": "SCHEMA_INVALID", "detail": "use FACET=VALUE", "where": ""}})
            return USAGE
        assumed.setdefault(name, []).append(value)
    found = catalog()
    card = found.card(args.card)
    result = progress_conclusion(card, assumed)
    emit(
        result
        | {
            "sources": found.sources.references(card.citations()),
            "evidence_digest": found.sources.digest,
        }
    )
    return NO_DECISION if result["outcome"] == "UNKNOWN" else OK


def _implementation(args: argparse.Namespace) -> int:
    emit(implementation_view(catalog(), args.implementation))
    return OK


def _count(args: argparse.Namespace) -> int:
    result = count(load_file(args.file))
    emit(result)
    return OK if result["outcome"] == "DETERMINED" else NO_DECISION


def _process(args: argparse.Namespace) -> int:
    emit(assess(load_file(args.file), Register(load_file(args.evidence))))
    return OK


def _claims(args: argparse.Namespace) -> int:
    found = catalog()
    card = found.card(args.card)
    emit(
        {
            "claim_record": claim_record(card, args.valid_until),
            "source_refs": source_refs(found, card),
        }
    )
    return OK


def _graph(args: argparse.Namespace) -> int:
    return run_graph(args, card_export(catalog(), "systems", args.items))


def _verify(args: argparse.Namespace) -> int:
    found = catalog()
    report = verify(found.sources, found.citations(), args.checkouts)
    states = [row["state"] for row in report]
    emit({"summary": {s: states.count(s) for s in sorted(set(states))}, "sources": report})
    if "CHANGED" in states:
        return REFUSED
    return NO_DECISION if "ABSENT" in states else OK


def configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")

    def add(
        name: str, text: str, run: Callable[[argparse.Namespace], int], *names: str
    ) -> argparse.ArgumentParser:
        sub = actions.add_parser(name, help=text)
        for item in names:
            kind: Any = Path if item in ("file", "checkouts") else str
            sub.add_argument(item, type=kind)
        sub.set_defaults(_systems=run)
        return sub

    add("cards", "list the cards", _cards).add_argument("--kind")
    add("card", "show one card with its sources and gaps", _card, "card")
    add("compare", "compare the assumptions of two cards", _compare, "left", "right")
    add("query", "check required facets at a pinned revision", _query, "file").add_argument(
        "--catalog", type=Path, help="directory with the catalog and its evidence register"
    )
    add(
        "progress", "check whether a progress guarantee carries over", _progress, "card"
    ).add_argument("--assume", action="append", default=[], metavar="FACET=VALUE")
    add(
        "implementation", "show what an implementation documents", _implementation, "implementation"
    )
    add("count", "count a synthetic vote", _count, "file")
    add("process", "read a decision process record", _process, "file").add_argument(
        "--evidence", type=Path, required=True, help="evidence register the record cites"
    )
    add("claims", "export a card as a core claim record", _claims, "card").add_argument(
        "--valid-until", required=True, metavar="UTC"
    )
    sub = add("graph", "write cards as typed claims for the claim graph", _graph)
    sub.add_argument("items", nargs="*", help="cards or implementations; all if none is named")
    configure_graph(sub)
    add("verify", "check every citation against local checkouts", _verify, "checkouts")


def run(args: argparse.Namespace) -> int:
    code: int = args._systems(args)
    return code


COMMANDS = (Command("systems", "compare mechanisms and their assumptions", configure, run),)
