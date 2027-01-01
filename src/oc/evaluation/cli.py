"""`oc evaluate`: run mock systems, score, assess, compare and check for leaks."""

from __future__ import annotations

import argparse
from pathlib import Path

from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, emit
from oc.core.extensions import Command
from oc.evaluation.benchmark import benchmark, qualification_plan
from oc.evaluation.criteria import assess, load_criteria
from oc.evaluation.harness import run
from oc.evaluation.lineage import contamination, suite_lineage
from oc.evaluation.mock import ROUTES, responder
from oc.evaluation.reasoning import benchmark_reasoning, score_reasoning
from oc.evaluation.report import aggregate, attach_review_effort, compare, score_submission
from oc.evaluation.scorer import require_current_scorer
from oc.evaluation.suite import KeyStore, Suite, composition


def _configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    check = actions.add_parser("check", help="verify a public suite, its keys and its scorer")
    check.add_argument("suite", type=Path)
    mock = actions.add_parser("mock", help="run a mock system and print its submission")
    mock.add_argument("suite", type=Path)
    mock.add_argument("--route", choices=ROUTES, required=True)
    mock.add_argument("--measure", action="store_true", help="measure wall and process CPU time")
    score = actions.add_parser("score", help="score a submission against a public suite")
    score.add_argument("suite", type=Path)
    score.add_argument("submission", type=Path)
    score.add_argument("--review-effort", type=Path, help="observed reviewer minutes by attempt")
    score.add_argument("--aggregate", action="store_true", help="omit the results of single cases")
    judge = actions.add_parser("assess", help="compare a report with criteria")
    judge.add_argument("report", type=Path)
    judge.add_argument("--criteria", default="qualification", metavar="NAME_OR_FILE")
    versus = actions.add_parser("compare", help="compare reports of several routes")
    versus.add_argument("reports", type=Path, nargs="+")
    lineage = actions.add_parser("lineage", help="print the lineage of a suite")
    lineage.add_argument("suite", type=Path)
    leaks = actions.add_parser("leaks", help="find links between splits in lineage files")
    leaks.add_argument("lineages", type=Path, nargs="+")
    bench = actions.add_parser("benchmark", help="compare routes on the fixed 30 public cases")
    bench.add_argument("suite", type=Path)
    bench.add_argument("--measure", action="store_true", help="measure wall and process CPU time")
    reasoning = actions.add_parser("reasoning", help="run a public reasoning development suite")
    reasoning.add_argument("suite", type=Path)
    mode = reasoning.add_mutually_exclusive_group()
    mode.add_argument("--measure", action="store_true", help="measure wall and process CPU time")
    mode.add_argument("--submission", type=Path, help="score a supplied public submission")
    reasoning.add_argument("--exposure", action="append", type=Path, default=[])
    actions.add_parser("plan", help="print the public specification for independent qualification")


def _keys(root: Path, suite: Suite) -> KeyStore:
    # No grant can be given here, so only public keys open from the command line.
    return KeyStore(root / "keys", suite)


def _run(args: argparse.Namespace) -> int:
    if args.action == "check":
        suite = Suite.load(args.suite)
        require_current_scorer(suite)
        emit(
            {
                "suite_digest": suite.digest,
                "split": suite.split,
                "scorer_current": True,
                "families": composition(suite, _keys(args.suite, suite)),
            }
        )
    elif args.action == "mock":
        suite = Suite.load(args.suite)
        require_current_scorer(suite)
        emit(
            run(suite, responder(args.route, suite, _keys(args.suite, suite)), measure=args.measure)
        )
    elif args.action == "score":
        suite = Suite.load(args.suite)
        submission = load_file(args.submission)
        if args.review_effort:
            submission = attach_review_effort(submission, load_file(args.review_effort))
        report = score_submission(suite, _keys(args.suite, suite), submission)
        emit(aggregate(report) if args.aggregate else report)
    elif args.action == "assess":
        named = args.criteria in ("qualification", "development")
        criteria = load_criteria(args.criteria) if named else load_file(Path(args.criteria))
        assessment = assess(load_file(args.report), criteria)
        emit(assessment)
        return OK if assessment["outcome"] == "MEETS_CRITERIA" else NO_DECISION
    elif args.action == "compare":
        emit(compare([load_file(path) for path in args.reports]))
    elif args.action == "lineage":
        emit(suite_lineage(Suite.load(args.suite)))
    elif args.action == "benchmark":
        emit(benchmark(args.suite, measure=args.measure))
    elif args.action == "reasoning":
        exposure = [load_file(path) for path in args.exposure]
        report = (
            score_reasoning(args.suite, load_file(args.submission), exposure=exposure)
            if args.submission
            else benchmark_reasoning(args.suite, measure=args.measure, exposure=exposure)
        )
        emit(report)
        if report["exposure"].get("outcome") == "CONTAMINATED":
            return NO_DECISION
    elif args.action == "plan":
        emit(qualification_plan())
    else:
        found = contamination([load_file(path) for path in args.lineages])
        emit(found)
        return OK if found["outcome"] == "CLEAN" else NO_DECISION
    return OK


COMMANDS = (Command("evaluate", "run and score evaluation cases", _configure, _run),)
