"""`oc impact`, `oc source` and `oc diagnose`."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, emit
from oc.core.contracts import Receipt
from oc.core.errors import OcError, Reason
from oc.core.extensions import Command
from oc.engineering.benchmark import evaluate
from oc.engineering.checks import check_record
from oc.engineering.compatibility import assess_changes
from oc.engineering.dependencies import inventory
from oc.engineering.diagnosis import diagnose, plan_patch
from oc.engineering.impact import analyze, explain_lines
from oc.engineering.performance import compare_performance
from oc.engineering.program import program_graph
from oc.engineering.review import assess_patch, review_change
from oc.engineering.ruby_ast import parse_symbols
from oc.engineering.scan import StaticIndex
from oc.engineering.sources import DirectorySource, GitSource


def open_index(repository: Path, revision: str) -> StaticIndex:
    if revision.startswith("fixture:"):
        return StaticIndex(DirectorySource(repository, revision))
    return StaticIndex(GitSource(repository, revision.removeprefix("git:")))


def _common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("repository", type=Path)
    parser.add_argument("--revision", required=True, help="full commit ID, or fixture:<name>")


def _configure_impact(parser: argparse.ArgumentParser) -> None:
    _common(parser)
    parser.add_argument("--event", default="pull_request", help="default: pull_request")
    parser.add_argument("path", nargs="+")


def _run_impact(args: argparse.Namespace) -> int:
    index = open_index(args.repository, args.revision)
    emit(analyze(index, args.path, event=args.event))
    return OK


def _configure_compatibility(parser: argparse.ArgumentParser) -> None:
    _common(parser)
    parser.add_argument("--base", required=True, help="the full earlier commit ID")
    parser.add_argument("path", nargs="+")


def _run_compatibility(args: argparse.Namespace) -> int:
    base = open_index(args.repository, args.base)
    head = open_index(args.repository, args.revision)
    result = assess_changes(base, head, args.path)
    emit(result)
    return NO_DECISION if result["verdict"] == "REVIEW_REQUIRED" else OK


def _configure_source(parser: argparse.ArgumentParser) -> None:
    _common(parser)
    parser.add_argument("--receipt", type=Path, action="append", default=[])
    parser.add_argument(
        "--ruby-ast", action="store_true", help="use local Ruby Ripper for a Ruby source span"
    )
    parser.add_argument("span", help="<path>:<line> or <path>:<first>-<last>")


def _run_source(args: argparse.Namespace) -> int:
    match = re.fullmatch(r"(.+):([1-9]\d{0,8})(?:-([1-9]\d{0,8}))?", args.span)
    if match is None:
        raise OcError(Reason.LOCATOR_INVALID, "expected <path>:<line>")
    index = open_index(args.repository, args.revision)
    start = int(match[2])
    receipts = [Receipt.from_dict(load_file(path)) for path in args.receipt]
    symbols = index.symbols()
    if args.ruby_ast:
        if not match[1].endswith(".rb"):
            raise OcError(Reason.LOCATOR_INVALID, "--ruby-ast requires a Ruby source file")
        symbols = parse_symbols(match[1], index.read(match[1]))
    emit(
        explain_lines(
            index, match[1], start, int(match[3] or start),
            symbols=symbols, receipts=receipts,
        )
    )  # fmt: skip
    return OK


def _configure_diagnose(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("bundle", type=Path, help="directory holding record.json and tree/")
    parser.add_argument("--repository", type=Path, help="a Git clone to use instead of tree/")
    parser.add_argument("--plan", metavar="JOB", help="plan a repair of this failed job instead")


def _run_diagnose(args: argparse.Namespace) -> int:
    record = check_record(load_file(args.bundle / "record.json"))
    index = open_index(args.repository or args.bundle / "tree", record["head"])
    diagnosis = diagnose(index, record)
    if args.plan:
        emit(plan_patch(index, diagnosis, args.plan))
        return OK
    emit(diagnosis)
    decided = all(f["verdict"] == "SUPPORTED" for f in diagnosis["failures"])
    explained = bool(diagnosis["failures"]) or diagnosis["required_satisfied"]
    return OK if decided and explained else NO_DECISION


def _configure_engineering(parser: argparse.ArgumentParser) -> None:
    commands = parser.add_subparsers(dest="action", required=True)
    graph = commands.add_parser("graph", help="inspect static symbols and dependencies")
    _common(graph)
    dependencies = commands.add_parser("dependencies", help="interpret declared dependency pins")
    _common(dependencies)
    change = commands.add_parser("change", help="compare two exact repository revisions")
    _common(change)
    change.add_argument("--base", required=True)
    patch = commands.add_parser("patch", help="assess a supplied patch without executing it")
    _common(patch)
    patch.add_argument("--base", required=True)
    patch.add_argument("--base-repository", type=Path)
    patch.add_argument("request", type=Path)
    perf = commands.add_parser("performance", help="compare matched offline observations")
    perf.add_argument("protocol", type=Path)
    perf.add_argument("samples", type=Path)
    benchmark = commands.add_parser(
        "benchmark", help="check the public synthetic engineering corpus"
    )
    benchmark.add_argument("root", type=Path)
    benchmark.add_argument("suite", type=Path)


def _run_engineering(args: argparse.Namespace) -> int:
    if args.action == "benchmark":
        result = evaluate(args.root, load_file(args.suite))
        emit(result)
        return (
            OK
            if all(
                result[key]["numerator"] == result[key]["denominator"]
                for key in ("top_cause", "code_explanation", "safe_patch_plan")
            )
            else NO_DECISION
        )
    if args.action == "performance":
        result = compare_performance(load_file(args.protocol), load_file(args.samples))
        emit(result)
        return OK if result["status"] == "WITHIN_LIMIT" else NO_DECISION
    head = open_index(args.repository, args.revision)
    if args.action == "graph":
        emit(program_graph(head))
    elif args.action == "dependencies":
        emit(inventory(head))
    else:
        if args.action == "patch":
            base = open_index(args.base_repository or args.repository, args.base)
            result = assess_patch(base, head, load_file(args.request))
            emit(result)
            return OK if result["status"] == "STATIC_REGRESSION_RESOLVED" else NO_DECISION
        result = review_change(open_index(args.repository, args.base), head)
        emit(result)
        return OK if result["status"] == "NO_CHANGES" else NO_DECISION
    return OK


COMMANDS = (
    Command("impact", "list what changed paths can affect", _configure_impact, _run_impact),
    Command("source", "explain lines at an exact revision", _configure_source, _run_source),
    Command(
        "compatibility",
        "review static changes to APIs, schemas and dependencies",
        _configure_compatibility,
        _run_compatibility,
    ),
    Command("diagnose", "rank causes of a failed CI run", _configure_diagnose, _run_diagnose),
    Command(
        "engineering",
        "review repository and engineering evidence",
        _configure_engineering,
        _run_engineering,
    ),
)
