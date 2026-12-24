"""`oc impact` and `oc source`."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from oc.core.canonical import load_file
from oc.core.cli import OK, emit
from oc.core.contracts import Receipt
from oc.core.errors import OcError, Reason
from oc.core.extensions import Command
from oc.engineering.impact import analyze, explain_lines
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


def _configure_source(parser: argparse.ArgumentParser) -> None:
    _common(parser)
    parser.add_argument("--receipt", type=Path, action="append", default=[])
    parser.add_argument("span", help="<path>:<line> or <path>:<first>-<last>")


def _run_source(args: argparse.Namespace) -> int:
    match = re.fullmatch(r"(.+):([1-9]\d{0,8})(?:-([1-9]\d{0,8}))?", args.span)
    if match is None:
        raise OcError(Reason.LOCATOR_INVALID, "expected <path>:<line>")
    index = open_index(args.repository, args.revision)
    start = int(match[2])
    receipts = [Receipt.from_dict(load_file(path)) for path in args.receipt]
    emit(
        explain_lines(
            index, match[1], start, int(match[3] or start),
            symbols=index.symbols(), receipts=receipts,
        )
    )  # fmt: skip
    return OK


COMMANDS = (
    Command("impact", "list what changed paths can affect", _configure_impact, _run_impact),
    Command("source", "explain lines at an exact revision", _configure_source, _run_source),
)
