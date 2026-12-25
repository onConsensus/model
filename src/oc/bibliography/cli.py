"""`oc bibliography`."""

from __future__ import annotations

import argparse
from pathlib import Path

from oc.bibliography.identifiers import parse
from oc.bibliography.library import Library, load_library
from oc.bibliography.site import read_papers
from oc.core.cli import NO_DECISION, OK, emit
from oc.core.extensions import Command
from oc.core.schema import validate
from oc.index.cli import add_repository, open_site


def _configure(parser: argparse.ArgumentParser) -> None:
    kinds = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    identify = kinds.add_parser("identify", help="write identifiers in their one normal form")
    identify.add_argument("text", nargs="+")
    resolve = kinds.add_parser("resolve", help="group stored provider responses into works")
    resolve.add_argument("folder", type=Path, help="folder with captures.json")
    resolve.add_argument("--as-of", required=True)
    papers = kinds.add_parser("papers", help="list the works the publication annotates")
    add_repository(papers)
    papers.add_argument("--as-of", required=True)


def _run(args: argparse.Namespace) -> int:
    if args.action == "identify":
        emit({"identifiers": [{"text": t, "identifier": str(parse(t))} for t in args.text]})
        return OK
    if args.action == "resolve":
        library = load_library(args.folder, args.as_of)
        emit({**library.to_dict(), "digest": library.digest})
        return NO_DECISION if library.review else OK
    papers, review = read_papers(open_site(args), args.as_of)
    library = Library([p.observation for p in papers], args.as_of)
    result = {
        "schema_version": "1.0",
        "revision": "git:" + args.revision,
        "papers": [p.to_dict() for p in papers],
        "review": [r.to_dict() for r in sorted({*review, *library.review})],
    }
    validate(result, "v1/bibliography/papers.schema.json")
    emit(result)
    return NO_DECISION if result["review"] else OK


COMMANDS = (Command("bibliography", "identify works, versions and copies", _configure, _run),)
