"""Registration of the retrieval area."""

from __future__ import annotations

import argparse
from functools import partial
from pathlib import Path

import oc
from oc.claims.graph import ClaimLog
from oc.claims.trace import ClaimGraph, Terms
from oc.core.canonical import load_file
from oc.core.cli import DENIED, NO_DECISION, OK, emit
from oc.core.contracts import Status, Task, check_version
from oc.core.errors import OcError, Reason
from oc.core.extensions import Command, Extension, Tool, known_tools
from oc.core.offline import DirectoryResolver
from oc.core.schema import validate
from oc.retrieval.gate import Gate
from oc.retrieval.reasons import RetrievalReason
from oc.retrieval.retriever import TOOL, LocalRetriever
from oc.retrieval.store import Store
from oc.review.ledger import ReviewLedger
from oc.rights.policy import RightsPolicy

_EXIT = {Status.ANSWERED: OK, Status.DENIED: DENIED}


def _configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("bundle", type=Path, help="see docs/retrieval.md for its files")
    parser.add_argument("--query", required=True)
    parser.add_argument("--limit", type=int, default=10)


def load_bundle(bundle: Path) -> tuple[Task, LocalRetriever]:
    """Index a bundle in memory, as its own task's audience."""
    task = Task.from_dict(load_file(bundle / "task.json"), known_tools=known_tools())
    reviews = ReviewLedger(load_file(bundle / "reviews.json"))
    rights = RightsPolicy.load(bundle / "policy.json", reviews)
    catalog = load_file(bundle / "catalog.json")
    check_version(catalog)
    validate(catalog, "v1/retrieval/catalog.schema.json")
    listed = {item["source_id"]: item for item in catalog["documents"]}
    if len(listed) != len(catalog["documents"]):
        raise OcError(Reason.DUPLICATE_ID, "source_id is repeated", where="/documents")
    claims = None
    if (bundle / "graph.json").exists():
        log = ClaimLog(load_file(bundle / "graph.json"))
        claims = ClaimGraph(log, reviews, Terms(rights, rights.revision, task.actor_role))
    store = Store(project=task.project)
    resolver = DirectoryResolver(bundle / "sources")
    gate = Gate(rights, task.policy_revision, task.actor_role, task.as_of)
    for source in task.source_refs:
        if source.source_id in listed:
            item = listed[source.source_id]
            store.admit(
                source,
                partial(resolver.read, source),
                gate,
                recorded_at=item["recorded_at"],
                purposes=item["purposes"],
            )
    return task, LocalRetriever(store, rights, claims)


def _run(args: argparse.Namespace) -> int:
    task, retriever = load_bundle(args.bundle)
    found = retriever.find(task, args.query, args.limit)
    receipt = found.receipt(oc.__version__)
    emit({"receipt": receipt.to_dict(), "response": found.to_dict()})
    return _EXIT.get(receipt.status, NO_DECISION)


EXTENSION = Extension(
    area="retrieval",
    tools=(Tool(TOOL, "read", "Find permitted text in the sources a task lists"),),
    commands=(Command("retrieve", "find permitted text for a task", _configure, _run),),
    reasons=RetrievalReason,
    issues=(14,),
)
