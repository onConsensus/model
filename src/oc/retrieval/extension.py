"""Registration of the retrieval area."""

from __future__ import annotations

import argparse
from functools import partial
from pathlib import Path

import oc
from oc.claims.graph import ClaimLog
from oc.core.canonical import load_file
from oc.core.cli import DENIED, NO_DECISION, OK, emit
from oc.core.contracts import Status, Task, check_version
from oc.core.errors import OcError, Reason
from oc.core.extensions import Command, Extension, Tool, known_tools
from oc.core.offline import DirectoryResolver
from oc.core.schema import validate
from oc.retrieval.counterevidence import RecordedCounterEvidence
from oc.retrieval.gate import Gate
from oc.retrieval.metadata import Filters, Metadata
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
    parser.add_argument("--revision", help="exact source revision")
    parser.add_argument("--domain")
    parser.add_argument("--methodology")
    parser.add_argument("--assumption", action="append", default=[])
    parser.add_argument("--evidence-status")
    parser.add_argument(
        "--scientific", action="store_true", help="expand terminology and report evidence coverage"
    )
    parser.add_argument(
        "--hops", type=int, default=0, help="follow up to three permitted reference hops"
    )
    parser.add_argument("--store", type=Path, help="private directory owned by the task audience")
    parser.add_argument(
        "--structured-segments",
        action="store_true",
        help="keep complete scientific Markdown blocks",
    )
    parser.add_argument(
        "--reconcile",
        action="store_true",
        help="purge derived material using this bundle's current policy and custodian audience",
    )


def load_bundle(
    bundle: Path,
    *,
    directory: Path | None = None,
    reconcile: bool = False,
    structured_segments: bool = False,
) -> tuple[Task, LocalRetriever]:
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
        if log.project != task.project:
            raise OcError(Reason.PROJECT_MISMATCH, "the claim graph belongs to another project")
        claims = RecordedCounterEvidence(log, reviews)
    store = Store(directory, project=task.project, structured_segments=structured_segments)
    resolver = DirectoryResolver(bundle / "sources")
    gate = Gate(rights, task.policy_revision, task.actor_role, task.as_of)
    if reconcile:
        if task.policy_revision != rights.revision:
            store.close()
            raise OcError(
                Reason.POLICY_REVISION_MISMATCH, "reconciliation needs the current policy"
            )
        store.reconcile(gate)
    for source in task.source_refs:
        if source.source_id in listed:
            item = listed[source.source_id]
            store.admit(
                source,
                partial(resolver.read, source),
                gate,
                recorded_at=item["recorded_at"],
                purposes=item["purposes"],
                metadata=Metadata.from_dict(item.get("metadata", {})),
            )
    return task, LocalRetriever(store, rights, claims)


def _run(args: argparse.Namespace) -> int:
    if args.reconcile and args.store is None:
        raise OcError(RetrievalReason.RETRIEVAL_STORE_UNSAFE, "--reconcile needs --store")
    task, retriever = load_bundle(
        args.bundle,
        directory=args.store,
        reconcile=args.reconcile,
        structured_segments=args.structured_segments,
    )
    try:
        filters = Filters(
            args.revision,
            args.domain,
            args.methodology,
            tuple(args.assumption),
            args.evidence_status,
        )
        found = retriever.find(
            task,
            args.query,
            args.limit,
            filters=filters,
            scientific=args.scientific,
            hops=args.hops,
        )
        receipt = found.receipt(oc.__version__)
        emit({"receipt": receipt.to_dict(), "response": found.to_dict()})
        return _EXIT.get(receipt.status, NO_DECISION)
    finally:
        retriever.store.close()


EXTENSION = Extension(
    area="retrieval",
    tools=(Tool(TOOL, "read", "Find permitted text in the sources a task lists"),),
    commands=(Command("retrieve", "find permitted text for a task", _configure, _run),),
    reasons=RetrievalReason,
    issues=(14,),
)
