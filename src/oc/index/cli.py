"""`oc index`, `oc trace page` and `oc trace source`."""

from __future__ import annotations

import argparse
import re
from collections import Counter
from pathlib import Path
from typing import Any

from oc.core.cli import OK, emit
from oc.core.errors import OcError, Reason
from oc.core.extensions import Command
from oc.core.schema import validate
from oc.index.changes import changes
from oc.index.reasons import IndexReason as R
from oc.index.science import coverage_report
from oc.index.site import SiteIndex
from oc.index.trace import trace_page, trace_source


def add_repository(parser: argparse.ArgumentParser) -> None:
    """The arguments every command that reads the publication shares."""
    parser.add_argument("repository", type=Path, help="local clone, read without a checkout")
    parser.add_argument("--revision", required=True, help="full commit ID")
    parser.add_argument("--current", metavar="REF", help="refuse unless this ref is at REVISION")


def open_site(args: argparse.Namespace) -> SiteIndex:
    index = SiteIndex.at(args.repository, args.revision)
    if args.current:
        index.tree.require_current(args.current)
    return index


def summary(index: SiteIndex, base: SiteIndex | None = None) -> dict[str, Any]:
    """A `v1/index/summary` document."""
    result = {
        "schema_version": "1.0",
        "revision": index.revision,
        "graph_digest": index.digest,
        "files": len(index.tree.entries),
        "kinds": dict(Counter(index.inventory_kind(path) for path in index.tree.entries)),
        "collections": dict(Counter(p.collection or "(none)" for p in index.pages.values())),
        "relations": dict(Counter(r.relation for r in index.references)),
        "blobs_read": index.read_count,
        "blobs_reused": index.reused,
        "coverage": index.coverage(),
        "unknowns": index.unknown_list(),
        "changes": changes(base, index) if base else None,
    }
    validate(result, "v1/index/summary.schema.json")
    return result


def _configure_index(parser: argparse.ArgumentParser) -> None:
    add_repository(parser)
    parser.add_argument(
        "--from", dest="base", help="index this commit first, then update from it and verify"
    )
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--graph", action="store_true", help="emit the full inventory and graph")
    output.add_argument(
        "--science", action="store_true", help="emit scientific structure and coverage"
    )


def _run_index(args: argparse.Namespace) -> int:
    if args.base is None:
        base, index = None, open_site(args)
    else:
        base = SiteIndex.at(args.repository, args.base)
        index = base.updated(args.repository, args.revision)
        if args.current:
            index.tree.require_current(args.current)
        clean = SiteIndex.at(args.repository, args.revision)
        if index.digest != clean.digest or (
            args.science and coverage_report(index) != coverage_report(clean)
        ):
            raise OcError(R.INDEX_REVISION_STALE, "the updated index differs from a clean one")
    if args.graph:
        document = index.to_dict()
        validate(document, "v1/index/graph.schema.json")
        emit(document)
    elif args.science:
        emit(coverage_report(index))
    else:
        emit(summary(index, base))
    return OK


def _configure_trace(parser: argparse.ArgumentParser) -> None:
    kinds = parser.add_subparsers(dest="trace", required=True, metavar="KIND")
    page = kinds.add_parser("page", help="list what one page is made from")
    add_repository(page)
    page.add_argument("page", help="address, redirect, source path or a paper's paper_url")
    source = kinds.add_parser("source", help="list the pages one file or line can reach")
    add_repository(source)
    source.add_argument("source", help="<path> or <path>:<line>")


def _run_trace(args: argparse.Namespace) -> int:
    index = open_site(args)
    if args.trace == "page":
        emit(trace_page(index, args.page))
        return OK
    match = re.fullmatch(r"(.+?)(?::([1-9]\d{0,8}))?", args.source)
    if match is None:
        raise OcError(Reason.LOCATOR_INVALID, "expected <path>:<line>")
    emit(trace_source(index, match[1], int(match[2]) if match[2] else None))
    return OK


COMMANDS = (
    Command("index", "index the publication at one commit", _configure_index, _run_index),
    Command("trace", "trace a page to its sources or back", _configure_trace, _run_trace),
)
