"""`oc factcheck`."""

from __future__ import annotations

import argparse
from pathlib import Path

from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, REFUSED, emit
from oc.core.extensions import Command
from oc.core.offline import DirectoryResolver, SnapshotPolicy
from oc.core.paths import read_below
from oc.factcheck.assessments import Assessments
from oc.factcheck.coverage import coverage
from oc.factcheck.facts import Evidence
from oc.factcheck.review import review
from oc.index.cli import add_repository, open_site


def _configure(parser: argparse.ArgumentParser) -> None:
    kinds = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    check = kinds.add_parser("review", help="list what a fact-checker must look at")
    check.add_argument("article", type=Path)
    check.add_argument("evidence", type=Path, help="evidence.json; its sources lie beside it")
    check.add_argument("--policy", type=Path, required=True, help="policy snapshot")
    check.add_argument("--as-of", required=True)
    check.add_argument("--assessment", type=Path, action="append", default=[],
                       help="output of `oc statistics assess`; may be repeated")  # fmt: skip
    explain = kinds.add_parser("coverage", help="explain what a study's result bindings cover")
    add_repository(explain)
    explain.add_argument("study")


def _run(args: argparse.Namespace) -> int:
    if args.action == "coverage":
        emit(coverage(open_site(args), args.study))
        return OK
    policy = SnapshotPolicy.load(args.policy)
    evidence = Evidence(
        DirectoryResolver(args.evidence.parent), policy, policy.revision, args.as_of
    )
    data = read_below(args.article.parent, args.article.name)
    result = review(data, load_file(args.evidence), evidence,
                    Assessments(load_file(path) for path in args.assessment))  # fmt: skip
    emit(result)
    if any(q["outcome"] == "FAIL" for q in result["queue"]):
        return REFUSED
    return NO_DECISION if result["queue"] else OK


COMMANDS = (Command("factcheck", "compare an article with its evidence", _configure, _run),)
