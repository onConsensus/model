"""`oc citations`."""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path

from oc.bibliography.library import Library, load_library
from oc.bibliography.notes import read_notes
from oc.bibliography.site import read_papers
from oc.citations.article import read_article
from oc.citations.check import Checker
from oc.citations.sources import read_texts
from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, REFUSED, emit
from oc.core.extensions import Command
from oc.core.offline import SnapshotPolicy
from oc.core.paths import read_below
from oc.core.schema import validate
from oc.index.cli import add_repository, open_site


def _configure(parser: argparse.ArgumentParser) -> None:
    kinds = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    check = kinds.add_parser("check", help="check one article against held sources")
    check.add_argument("article", type=Path)
    check.add_argument("folder", type=Path, help="captures.json, notes.json and texts.json")
    check.add_argument("--policy", type=Path, required=True, help="policy snapshot")
    survey = kinds.add_parser("survey", help="count citations of the publication by outcome")
    add_repository(survey)
    for item in (check, survey):
        item.add_argument("--as-of", required=True)


def _run(args: argparse.Namespace) -> int:
    empty = SnapshotPolicy({"schema_version": "1.0", "project": "onconsensus", "rules": []})
    if args.action == "check":
        policy = SnapshotPolicy.load(args.policy)
        library = load_library(args.folder, args.as_of)
        texts = load_file(args.folder / "texts.json")
        validate(texts, "v1/citations/source_texts.schema.json")
        checker = Checker(
            library, read_texts(texts["texts"]), policy, policy.revision,
            notes=read_notes(load_file(args.folder / "notes.json"), library),
        )  # fmt: skip
        data = read_below(args.article.parent, args.article.name)
        dossier = checker.dossier(read_article(data))
        emit(dossier)
        outcomes = {c["outcome"] for c in dossier["citations"]}
        if "mismatch" in outcomes or any(p["outcome"] == "FAIL" for p in dossier["problems"]):
            return REFUSED
        support = {c["support_code"] for c in dossier["citations"]}
        open_ = outcomes - {"verified_locator"} or dossier["problems"] or support - {None}
        return NO_DECISION if open_ else OK
    index = open_site(args)
    papers, _ = read_papers(index, args.as_of)
    local = {p.local_url: p.paper_url for p in papers if p.local_url}
    library = Library([p.observation for p in papers], args.as_of)
    checker = Checker(library, {}, empty, empty.revision, local_pages=local)
    pages = []
    for page in index.collection("posts") + index.collection("papers"):
        if not page.visible(args.as_of):
            continue
        dossier = checker.dossier(read_article(index.read(page.path)))
        pages.append({
            "path": page.path, "article": dossier["article"],
            "outcomes": dict(Counter(c["outcome"] for c in dossier["citations"])),
            "codes": dict(Counter(
                c["code"] for one in dossier["citations"] for c in one["checks"] if c["code"])),
            "problems": dict(Counter(p["code"] for p in dossier["problems"])),
        })  # fmt: skip
    result = {"schema_version": "1.0", "revision": "git:" + args.revision, "pages": pages}
    validate(result, "v1/citations/survey.schema.json")
    emit(result)
    return NO_DECISION


COMMANDS = (Command("citations", "check citations and quotations", _configure, _run),)
