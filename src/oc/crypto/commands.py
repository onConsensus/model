"""`oc crypto ...`"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path

from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, REFUSED, emit
from oc.core.extensions import Command
from oc.core.paths import read_below
from oc.crypto.keys import KeyHistory
from oc.crypto.library import installed
from oc.crypto.privacy import assess_privacy
from oc.crypto.proofs import assess_proof, assess_vectors
from oc.crypto.signatures import assess_signatures
from oc.crypto.support import Shelf, catalog
from oc.systems.catalog import Card, Catalog, compare
from oc.systems.claims import card_export
from oc.systems.evidence import verify
from oc.systems.graph import configure_graph, run_graph


def _cards(_: argparse.Namespace) -> int:
    found = catalog()
    cards = [
        {"card_id": c.card_id, "name": c.name, "node_id": c.node_id, "gaps": len(c.gaps)}
        for c in found.cards.values()
    ]
    emit(
        {
            "catalog_digest": found.digest,
            "evidence_digest": found.sources.digest,
            "taxonomy": found.document["taxonomy"],
            "cards": cards,
        }
    )
    return OK


def _card(args: argparse.Namespace) -> int:
    found = catalog()
    card = found.card(args.card)
    works = [found.sources.works[work] for work in card.works]
    emit(
        {
            "card": card.to_dict(),
            "works": works,
            "evidence_digest": found.sources.digest,
            "sources": _references(found, card),
        }
    )
    return OK


def _compare(args: argparse.Namespace) -> int:
    found = catalog()
    delta = compare(found, args.left, args.right)
    emit(
        delta
        | {
            "evidence_digest": found.sources.digest,
            "sources": _references(found, found.card(args.left), found.card(args.right)),
        }
    )
    return OK


def _references(found: Catalog, *cards: Card) -> list[dict[str, object]]:
    source_ids = {
        citation.source_id
        for card in cards
        for facet in card.facets.values()
        for citation in facet.citations
    }
    return [
        {"source": entry.source.to_dict(), "role": entry.role}
        for source_id in sorted(source_ids)
        for entry in (found.sources.entries[source_id],)
    ]


def _signatures(args: argparse.Namespace) -> int:
    presented = None
    if args.object is not None:
        presented = read_below(args.object.parent, args.object.name)
    result = assess_signatures(
        load_file(args.file),
        None if args.history is None else KeyHistory(load_file(args.history)),
        presented,
        Shelf(args.records),
        installed(),
    )
    emit(result)
    return {"MET": OK, "NOT_MET": REFUSED, "UNKNOWN": NO_DECISION}[result["requirement"]["state"]]


def _privacy(args: argparse.Namespace) -> int:
    result = assess_privacy(load_file(args.file), args.use, Shelf(args.records))
    emit(result)
    if result["parameters"] == "INCONSISTENT" or result["use"] == "NOT_PERMITTED":
        return REFUSED
    return OK if result["use"] == "PERMITTED" else NO_DECISION


def _proof(args: argparse.Namespace) -> int:
    result = assess_proof(load_file(args.file), Shelf(args.records))
    emit(result)
    if (
        result["outcome"] == "RECORDED_INVALID"
        or result["statement"] == "DIFFERS"
        or result["setup"] == "CONFLICT"
        or result["disclosure"] == "MAY_DISCLOSE"
        or result["provenance"] == "INVALID"
    ):
        return REFUSED
    # A recorded proof was not verified here, so it never exits as a success.
    return NO_DECISION


def _vectors(args: argparse.Namespace) -> int:
    result = assess_vectors(load_file(args.file), Shelf(args.records))
    emit(result)
    if result["use"] == "REFUSED" or result["conformance"] in ("VECTORS_FAILED", "NOT_COMPARABLE"):
        return REFUSED
    return OK if result["conformance"] == "VECTORS_PASSED" else NO_DECISION


def _graph(args: argparse.Namespace) -> int:
    return run_graph(args, card_export(catalog(), "crypto", args.items))


def _verify(args: argparse.Namespace) -> int:
    found = catalog()
    report = verify(found.sources, found.citations(), args.checkouts)
    emit({"sources": report})
    states = {row["state"] for row in report}
    if "CHANGED" in states:
        return REFUSED
    return OK if states == {"VERIFIED"} else NO_DECISION


def configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")

    def add(
        name: str, text: str, run: Callable[[argparse.Namespace], int], *names: str
    ) -> argparse.ArgumentParser:
        sub = actions.add_parser(name, help=text)
        for item in names:
            sub.add_argument(item)
        sub.set_defaults(_crypto=run)
        return sub

    def reader(
        name: str, text: str, run: Callable[[argparse.Namespace], int]
    ) -> argparse.ArgumentParser:
        sub = add(name, text, run)
        sub.add_argument("file", type=Path)
        sub.add_argument("--records", type=Path, help="folder with the supporting files")
        return sub

    add("cards", "list the primitives", _cards)
    add("card", "show one primitive with its sources and gaps", _card, "card")
    add("compare", "compare two primitives", _compare, "left", "right")
    sub = reader("signatures", "read recorded signatures", _signatures)
    sub.add_argument("--history", type=Path, help="key history")
    sub.add_argument("--object", type=Path, help="the exact file that was signed")
    sub = reader("privacy", "read a privacy statement", _privacy)
    sub.add_argument("--use", help="the use you have in mind")
    reader("proof", "read a recorded proof", _proof)
    reader("vectors", "check whether test vectors may be used", _vectors)
    sub = add("graph", "write cards as typed claims for the claim graph", _graph)
    sub.add_argument("items", nargs="*", help="primitives; all if none is named")
    configure_graph(sub)
    add("verify", "check the cited lines against local checkouts", _verify).add_argument(
        "checkouts", type=Path, help="folder with <owner>/<repository> checkouts"
    )


def run(args: argparse.Namespace) -> int:
    code: int = args._crypto(args)
    return code


COMMANDS = (Command("crypto", "read recorded cryptographic evidence", configure, run),)
