"""`oc gap`: where failures start, and whether a repair is worth proposing."""

from __future__ import annotations

import argparse
from pathlib import Path

from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, emit
from oc.core.extensions import Command
from oc.evaluation.report import score_submission
from oc.evaluation.suite import KeyStore, Suite
from oc.gap.analysis import analyse, observe
from oc.gap.memo import write_memo


def _configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    watch = actions.add_parser("observe", help="read failures from a run on a public suite")
    watch.add_argument("suite", type=Path)
    watch.add_argument("submission", type=Path)
    watch.add_argument("--given", type=Path, help="submission of a run that was given the evidence")
    group = actions.add_parser("analyse", help="group failures by the stage where they start")
    group.add_argument("observations", type=Path)
    memo = actions.add_parser("memo", help="compare repairs for an owner decision")
    memo.add_argument("observations", type=Path)
    memo.add_argument("--plan", type=Path, required=True)
    memo.add_argument("--as-of", required=True)
    memo.add_argument("--verdict", type=Path, help="verdict of an independent qualification")


def _run(args: argparse.Namespace) -> int:
    if args.action == "observe":
        suite = Suite.load(args.suite)
        keys = KeyStore(args.suite / "keys", suite)
        submission = load_file(args.submission)
        second = load_file(args.given) if args.given else None
        given = (second, score_submission(suite, keys, second)) if second else None
        report = score_submission(suite, keys, submission)
        emit(observe(suite, keys, submission, report, given))
        return OK
    analysis = analyse(load_file(args.observations))
    if args.action == "analyse":
        emit(analysis)
        return OK
    verdict = load_file(args.verdict) if args.verdict else None
    emit(write_memo(analysis, load_file(args.plan), args.as_of, verdict))
    return NO_DECISION  # the owner decides


COMMANDS = (Command("gap", "find where failures start and compare repairs", _configure, _run),)
