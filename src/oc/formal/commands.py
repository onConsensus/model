"""`oc formal ...`"""

from __future__ import annotations

import argparse
from functools import cache
from pathlib import Path

from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, REFUSED, emit
from oc.core.contracts import SourceRef, parse_time
from oc.core.errors import OcError, Reason
from oc.core.extensions import Command
from oc.core.interfaces import Action, RightsResult
from oc.core.paths import read_below
from oc.core.schema import validate
from oc.engineering.sources import GitSource
from oc.formal.claims import dossier_export
from oc.formal.dossier import Dossier
from oc.formal.expressions import evaluate_case
from oc.formal.probability import threshold_probability, vote_model
from oc.formal.reasons import FormalReason
from oc.formal.records import ADAPTERS, enumerate_majorities, read
from oc.formal.review import review
from oc.formal.temporal import check_temporal
from oc.review.ledger import ReviewLedger
from oc.rights.policy import RightsPolicy
from oc.systems.evidence import Citation, Register, verify
from oc.systems.graph import configure_graph, run_graph

DATA = Path(__file__).resolve().parent / "data"


@cache
def sources() -> Register:
    return Register(load_file(DATA / "evidence.json"))


def library() -> dict[str, Dossier]:
    """The dossiers that ship with this package."""
    found = [Dossier(load_file(p), sources()) for p in sorted((DATA / "dossiers").glob("*.json"))]
    return {item.document["dossier_id"]: item for item in found}


def _list(_: argparse.Namespace) -> int:
    emit(
        {
            "dossiers": [
                {
                    "dossier_id": name,
                    "dossier_version": item.document["dossier_version"],
                    "title": item.document["title"],
                }
                for name, item in library().items()
            ]
        }
    )
    return OK


def _chosen(args: argparse.Namespace) -> Dossier:
    if args.name is not None:
        found = library().get(args.name)
        if found is None:
            raise OcError(FormalReason.FORMAL_REFERENCE_UNKNOWN, "no dossier has this name")
        return found
    known = sources() if args.evidence is None else Register(load_file(args.evidence))
    return Dossier(load_file(args.file), known)


def _graph(args: argparse.Namespace) -> int:
    return run_graph(args, dossier_export(_chosen(args)))


def _review(args: argparse.Namespace) -> int:
    sheet = review(_chosen(args), args.without)
    emit(sheet)
    states = {row["state"] for rows in sheet["sheet"].values() for row in rows}
    if states & {"REJECTED", "INVALIDATED"}:
        return REFUSED
    return NO_DECISION if "OPEN" in states or sheet["open_obligations"] else OK


def _check_record_rights(args: argparse.Namespace, source: SourceRef) -> None:
    options = (args.policy, args.policy_revision, args.audience, args.as_of)
    if all(value is None for value in options) and args.reviews is None:
        return
    if any(value is None for value in options):
        raise OcError(
            Reason.SCHEMA_INVALID,
            "source policy, revision, audience and as-of date are needed together",
        )
    reviews = None if args.reviews is None else ReviewLedger(load_file(args.reviews))
    policy = RightsPolicy.load(args.policy, reviews)
    now = parse_time(args.as_of)
    decision = policy.evaluate(
        source, None, Action.RETRIEVE_LOCAL, args.audience, args.as_of, args.policy_revision
    )
    if decision.result == RightsResult.DENY:
        raise OcError(Reason.RIGHTS_DENIED, "access to the recorded output is denied")
    if (
        decision.result != RightsResult.ALLOW
        or decision.policy_revision != args.policy_revision
        or (decision.expires is not None and parse_time(decision.expires) <= now)
    ):
        raise OcError(Reason.RIGHTS_UNKNOWN, "permission for the recorded output is unresolved")


def _record(args: argparse.Namespace) -> int:
    source = SourceRef.from_dict(load_file(args.source))
    if source.sensitivity != "public":
        raise OcError(
            FormalReason.FORMAL_RECORD_UNREADABLE,
            "record requires a public source from an authorized local snapshot",
        )
    _check_record_rights(args, source)
    if source.revision.startswith("git:"):
        data = GitSource(args.checkout, source.revision.removeprefix("git:")).read(source.path)
    else:
        data = read_below(args.checkout, source.path)
    record = read(args.adapter, data, source, args.case)
    emit(record)
    return OK


def _overlap(args: argparse.Namespace) -> int:
    emit(enumerate_majorities(args.first.split(","), args.second.split(",")))
    return OK


def _probability(args: argparse.Namespace) -> int:
    result = threshold_probability(args.voters, args.threshold, args.chance)
    validate(result, "v1/formal/vote_probability.schema.json")
    emit(result)
    return OK


def _evaluate(args: argparse.Namespace) -> int:
    result = evaluate_case(load_file(args.file))
    emit(result)
    return {"NO_DECISION": NO_DECISION, "COUNTEREXAMPLE": REFUSED, "CHECKED": OK}[result["status"]]


def _temporal(args: argparse.Namespace) -> int:
    result = check_temporal(load_file(args.file))
    emit(result)
    return OK if result["status"] == "HOLDS_IN_MODEL" else REFUSED


def _vote_model(args: argparse.Namespace) -> int:
    emit(vote_model(load_file(args.file)))
    return OK


def _verify(args: argparse.Namespace) -> int:
    rows = [
        row
        for item in library().values()
        for key in ("statements", "steps", "obligations")
        for row in item.document[key]
    ]
    citations = [Citation.from_dict(c) for row in rows for c in row["citations"]]
    report = verify(sources(), citations, args.checkouts)
    emit({"sources": report})
    return OK if all(row["state"] == "VERIFIED" for row in report) else NO_DECISION


def configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    sub = actions.add_parser("list", help="list the dossiers")
    sub.set_defaults(_formal=_list)

    def reader(action: str, text: str) -> argparse.ArgumentParser:
        sub = actions.add_parser(action, help=text)
        which = sub.add_mutually_exclusive_group(required=True)
        which.add_argument("name", nargs="?", help="a dossier of this package")
        which.add_argument("--file", type=Path, help="a dossier file")
        sub.add_argument("--evidence", type=Path, help="evidence register that --file cites")
        return sub

    sub = reader("graph", "write a dossier as typed claims for the claim graph")
    configure_graph(sub)
    sub.set_defaults(_formal=_graph)
    sub = reader("review", "work out what the evidence supports")
    sub.add_argument(
        "--without", action="append", default=[], metavar="STATEMENT", help="suppose it fails"
    )
    sub.set_defaults(_formal=_review)
    sub = actions.add_parser("record", help="read recorded checker output")
    sub.add_argument("adapter", choices=sorted(ADAPTERS))
    sub.add_argument("checkout", type=Path, help="local checkout that holds the record")
    sub.add_argument("--source", type=Path, required=True, help="SourceRef of the record")
    sub.add_argument("--case", required=True)
    sub.add_argument(
        "--policy", type=Path, help="evaluate local rights before reading the recording"
    )
    sub.add_argument("--reviews", type=Path, help="human review ledger for the rights policy")
    sub.add_argument("--policy-revision")
    sub.add_argument("--audience")
    sub.add_argument("--as-of")
    sub.set_defaults(_formal=_record)
    sub = actions.add_parser("overlap", help="compare the majorities of two small member sets")
    sub.add_argument("first", help="comma-separated members")
    sub.add_argument("second", help="comma-separated members")
    sub.set_defaults(_formal=_overlap)
    sub = actions.add_parser("verify", help="check the cited lines against local checkouts")
    sub.add_argument("checkouts", type=Path, help="folder with <owner>/<repository> checkouts")
    sub.set_defaults(_formal=_verify)
    sub = actions.add_parser("evaluate", help="evaluate an exact finite mathematical expression")
    sub.add_argument("file", type=Path)
    sub.set_defaults(_formal=_evaluate)
    sub = actions.add_parser("temporal", help="check a bounded transition property")
    sub.add_argument("file", type=Path)
    sub.set_defaults(_formal=_temporal)
    sub = actions.add_parser(
        "vote-model", help="calculate an exact heterogeneous independent-vote distribution"
    )
    sub.add_argument("file", type=Path)
    sub.set_defaults(_formal=_vote_model)
    sub = actions.add_parser("probability", help="calculate an exact independent-vote threshold")
    sub.add_argument("voters", type=int)
    sub.add_argument("threshold", type=int)
    sub.add_argument("--chance", required=True, help="rational probability per affirmative vote")
    sub.set_defaults(_formal=_probability)


def run(args: argparse.Namespace) -> int:
    code: int = args._formal(args)
    return code


COMMANDS = (Command("formal", "review mathematical claims", configure, run),)
