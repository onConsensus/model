"""`oc gap`: where failures start, and whether a repair is worth proposing."""

from __future__ import annotations

import argparse
from pathlib import Path

from oc.core.canonical import load_file, loads
from oc.core.cli import NO_DECISION, OK, emit
from oc.core.errors import OcError
from oc.core.extensions import Command
from oc.core.offline import DirectoryResolver, SnapshotPolicy
from oc.core.paths import read_below
from oc.evaluation.report import score_submission
from oc.evaluation.suite import PUBLIC_SPLIT, Case, KeyStore, Suite
from oc.evaluation.suite import load_document as load_evaluation_document
from oc.gap.analysis import analyse, observe
from oc.gap.comparison import measure
from oc.gap.memo import write_memo
from oc.gap.reasons import GapReason as R
from oc.gap.research import assess_trial, roadmap


def _configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    watch = actions.add_parser("observe", help="read failures from a run on a public suite")
    watch.add_argument("suite", type=Path)
    watch.add_argument("submission", type=Path)
    watch.add_argument("--given", type=Path, help="submission of a run that was given the evidence")
    group = actions.add_parser("analyse", help="group failures by the stage where they start")
    group.add_argument("observations", type=Path)
    comparison = actions.add_parser("compare", help="summarize paired aggregate measurements")
    comparison.add_argument("comparison", type=Path)
    queue = actions.add_parser("roadmap", help="plan controlled repairs from observed failures")
    queue.add_argument("observations", type=Path)
    trial = actions.add_parser("trial", help="assess a paired comparison by frozen study blocks")
    trial.add_argument("protocol", type=Path)
    trial.add_argument("trial", type=Path)
    memo = actions.add_parser("memo", help="compare repairs for an owner decision")
    memo.add_argument("observations", type=Path)
    memo.add_argument("--plan", type=Path, required=True)
    memo.add_argument("--as-of", required=True)
    memo.add_argument("--verdict", type=Path, help="verdict of an independent qualification")


def _public_suite(root: Path) -> Suite:
    manifest = loads(read_below(root, "suite.json"))
    if not isinstance(manifest, dict) or manifest.get("split") != PUBLIC_SPLIT:
        raise OcError(R.GAP_HELD_OUT, "observation requires the public development manifest")
    load_evaluation_document(manifest, "suite")
    if (root / "keys").is_symlink():
        raise OcError(R.GAP_DOCUMENT_INVALID, "public key directory cannot be a symbolic link")
    return Suite(manifest, [
        Case.from_dict(loads(read_below(root, f"cases/{item['case_id']}.json")))
        for item in manifest["cases"]
    ], SnapshotPolicy(loads(read_below(root, "policy.json"))), DirectoryResolver(root))  # fmt: skip


def _execute(args: argparse.Namespace) -> int:
    if args.action == "observe":
        suite = _public_suite(args.suite)
        keys = KeyStore(args.suite / "keys", suite)
        submission = load_file(args.submission)
        second = load_file(args.given) if args.given else None
        given = (second, score_submission(suite, keys, second)) if second else None
        report = score_submission(suite, keys, submission)
        emit(observe(suite, keys, submission, report, given))
        return OK
    if args.action == "compare":
        emit(measure(load_file(args.comparison)))
        return OK
    if args.action == "roadmap":
        emit(roadmap(load_file(args.observations)))
        return OK
    if args.action == "trial":
        assessment = assess_trial(load_file(args.protocol), load_file(args.trial))
        emit(assessment)
        return NO_DECISION if assessment["outcome"] == "NO_DECISION" else OK
    analysis = analyse(load_file(args.observations))
    if args.action == "analyse":
        emit(analysis)
        return OK
    verdict = load_file(args.verdict) if args.verdict else None
    emit(write_memo(analysis, load_file(args.plan), args.as_of, verdict))
    return NO_DECISION  # the owner decides


def _run(args: argparse.Namespace) -> int:
    try:
        return _execute(args)
    except OcError as error:
        raise OcError(error.code, "gap input or evidence was refused") from None


COMMANDS = (Command("gap", "find where failures start and compare repairs", _configure, _run),)
