"""`oc literature`."""

from __future__ import annotations

import argparse
from pathlib import Path

from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, emit
from oc.core.extensions import Command
from oc.core.offline import SnapshotPolicy
from oc.literature.corpus import load_corpus
from oc.literature.measure import measure
from oc.literature.search import MODES, RecordedReranker, Search


def _configure(parser: argparse.ArgumentParser) -> None:
    kinds = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    search = kinds.add_parser("search", help="compare the literature on one question")
    check = kinds.add_parser("measure", help="compare the search modes on fixed questions")
    for item in (search, check):
        item.add_argument("folder", type=Path, help="captures, notes, stances and lexicon")
        item.add_argument("--as-of", required=True)
        item.add_argument("--policy", type=Path, required=True, help="policy snapshot")
        item.add_argument("--audience", default="editor")
    search.add_argument("question")
    search.add_argument("--mode", choices=MODES, default="hybrid")
    search.add_argument("--limit", type=int, default=5, choices=range(1, 21), metavar="1-20")
    search.add_argument("--order", type=Path, help="recorded order for --mode reranked")
    search.add_argument("--hosted", action="store_true", help="the result leaves this machine")
    check.add_argument("questions", type=Path)


def _run(args: argparse.Namespace) -> int:
    policy = SnapshotPolicy.load(args.policy)
    corpus = load_corpus(args.folder, args.as_of, policy, policy.revision)
    if args.action == "measure":
        emit(measure(Search(corpus, audience=args.audience), load_file(args.questions)))
        return OK
    order = RecordedReranker.load(args.order, corpus.digest) if args.order else None
    search = Search(corpus, audience=args.audience, hosted=args.hosted, reranker=order)
    result = search.run(args.question, mode=args.mode, limit=args.limit)
    emit(result)
    return OK if result["rows"] else NO_DECISION


COMMANDS = (Command("literature", "search the literature by question", _configure, _run),)
