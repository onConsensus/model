"""`oc crypto ...`"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path

from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, REFUSED, emit
from oc.core.contracts import SourceRef
from oc.core.errors import OcError, Reason
from oc.core.extensions import Command
from oc.core.paths import read_below
from oc.crypto.access import EvidenceAccess, LocalSources
from oc.crypto.keys import KeyHistory
from oc.crypto.library import installed
from oc.crypto.privacy import assess_privacy
from oc.crypto.profiles import profiles
from oc.crypto.proofs import assess_proof, assess_vectors
from oc.crypto.signatures import assess_signatures
from oc.crypto.support import Shelf, catalog
from oc.crypto.vectors import execute_vectors
from oc.review.ledger import ReviewLedger
from oc.rights.policy import RightsPolicy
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


def _access(args: argparse.Namespace) -> EvidenceAccess:
    reviews = None if args.reviews is None else ReviewLedger(load_file(args.reviews))
    return EvidenceAccess(
        RightsPolicy.load(args.policy, reviews),
        LocalSources(args.sources),
        args.audience,
        args.as_of,
        args.policy_revision,
        reviews,
    )


def _profiles(args: argparse.Namespace) -> int:
    found = profiles()
    items = found.items.values() if args.profile is None else (found.get(args.profile),)
    emit(
        {
            "schema_version": "1.0",
            "profile_digest": found.digest,
            "profiles": [found.describe(row) for row in items],
        }
    )
    return OK


def _security_claim(args: argparse.Namespace) -> int:
    report = profiles().assess(load_file(args.file), _access(args))
    emit(report)
    if report["state"] == "DOCUMENTED_CONDITIONAL":
        return OK
    if report["state"] in ("UNSUPPORTED", "STALE") or report["reason"] == Reason.RIGHTS_DENIED:
        return REFUSED
    return NO_DECISION


def _proof_compare(args: argparse.Namespace) -> int:
    access, measurements = None, None
    if args.measurements:
        if any(
            value is None
            for value in (
                args.policy,
                args.sources,
                args.audience,
                args.as_of,
                args.policy_revision,
            )
        ):
            raise OcError(Reason.SCHEMA_INVALID, "measurement comparison requires evidence access")
        access = _access(args)
        first, second = args.measurements
        measurements = SourceRef.from_dict(load_file(first)), SourceRef.from_dict(load_file(second))
    result = profiles().compare(args.left, args.right, access=access, measurements=measurements)
    emit(result)
    if measurements is None:
        return OK
    return {"REPORTED": OK, "INCOMPARABLE": REFUSED, "UNKNOWN": NO_DECISION}[
        result["quantitative"]["state"]
    ]


def _audit_profile(args: argparse.Namespace) -> int:
    found = profiles()
    report = found.audit(found.profile_citations(found.get(args.profile)), _access(args))
    emit({"schema_version": "1.0", "profile_digest": found.digest, "sources": report})
    states = {row["state"] for row in report}
    if states & {
        Reason.PATH_ESCAPE,
        Reason.DIGEST_MISMATCH,
        Reason.LOCATOR_INVALID,
        Reason.RIGHTS_DENIED,
    }:
        return REFUSED
    return OK if states == {"VERIFIED"} else NO_DECISION


def _verify_vectors(args: argparse.Namespace) -> int:
    report = execute_vectors(load_file(args.file), Shelf(args.records), _access(args), installed())
    emit(report)
    return {"PASSED": OK, "FAILED": REFUSED, "REFUSED": REFUSED, "UNKNOWN": NO_DECISION}[
        report["state"]
    ]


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

    def access(sub: argparse.ArgumentParser, *, required: bool = True) -> None:
        sub.add_argument("--policy", type=Path, required=required)
        sub.add_argument("--policy-revision", required=required)
        sub.add_argument("--reviews", type=Path, help="optional human review ledger")
        sub.add_argument("--sources", type=Path, required=required, help="authorized snapshot root")
        sub.add_argument("--as-of", required=required)
        sub.add_argument("--audience", required=required)

    add("profiles", "describe versioned mechanisms", _profiles).add_argument("profile", nargs="?")
    sub = add("proof-compare", "compare exact proof profiles", _proof_compare, "left", "right")
    sub.add_argument("--measurements", nargs=2, type=Path, metavar=("LEFT_REF", "RIGHT_REF"))
    access(sub, required=False)
    sub = add("security-claim", "check a bounded property claim", _security_claim)
    sub.add_argument("file", type=Path)
    access(sub)
    access(add("audit-profile", "check cited bytes under local policy", _audit_profile, "profile"))
    access(reader("verify-vectors", "verify approved exact-byte public cases", _verify_vectors))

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
