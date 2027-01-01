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
from oc.factcheck.dossier import dossier
from oc.factcheck.facts import Evidence
from oc.factcheck.review import review
from oc.index.cli import add_repository, open_site


def _configure(parser: argparse.ArgumentParser) -> None:
    kinds = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    for name, help_text in (
        ("review", "list what a fact-checker must look at"),
        ("dossier", "check scientific structure and revision-bound technical evidence"),
    ):
        check = kinds.add_parser(name, help=help_text)
        check.add_argument("article", type=Path)
        check.add_argument("evidence", type=Path, help="review input; source files lie beside it")
        check.add_argument("--policy", type=Path, required=True, help="policy snapshot")
        check.add_argument("--as-of", required=True)
        if name == "review":
            check.add_argument(
                "--assessment",
                type=Path,
                action="append",
                default=[],
                help="output of `oc statistics assess`; may be repeated",
            )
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
    document = load_file(args.evidence)
    if args.action == "dossier":
        result = dossier(data, document, evidence)
        findings = result["findings"]
    else:
        result = review(data, document, evidence,
                        Assessments(load_file(path) for path in args.assessment))  # fmt: skip
        findings = result["queue"]
    emit(result)
    if any(finding["outcome"] == "FAIL" for finding in findings):
        return REFUSED
    return NO_DECISION if findings else OK


COMMANDS = (Command("factcheck", "compare an article with its evidence", _configure, _run),)
