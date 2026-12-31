"""Builds synthetic libraries to search. Every text and every rule is invented.

Run `python tests/retrieval/libraries.py` to rewrite the committed fixtures.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import oc_testing
from claims.graphs import AS_OF, REPOSITORY, REVISION, T0, T1, Graph, people, policy
from oc.core.canonical import digest_bytes, pretty
from oc.core.contracts import SourceRef, Task
from oc.core.extensions import known_tools
from oc.retrieval.gate import Gate
from oc.retrieval.metadata import Metadata
from oc.retrieval.retriever import LocalRetriever
from oc.retrieval.store import Store
from oc.review.ledger import ReviewLedger
from oc.rights.policy import RightsPolicy

LEASE = b"# Lease notes\n\nThe leader renews its lease before the quorum timeout.\n"
CLOCK = b"# Clock notes\n\nClock drift can break a lease. Measure drift in the simulation.\n"
CANARY = "zebrafinch"
SECRET = f"# Lease quorum leader {CANARY}\n\nlease lease leader leader quorum\n".encode()


_EMPTY_METADATA = Metadata()


def source(name: str, data: bytes, **changes: Any) -> dict[str, Any]:
    return {
        "source_id": name,
        "project": "onconsensus",
        "kind": "repository_file",
        "repository": REPOSITORY,
        "revision": REVISION,
        "path": f"open/{name}.md",
        "digest": digest_bytes(data),
        "sensitivity": "public",
    } | changes


class Library:
    """Sources, a policy and a store. `store` can be shared to test a warm cache."""

    def __init__(self, store: Store | None = None, document: dict[str, Any] | None = None) -> None:
        self.store = store or Store()
        self.document = document or policy()
        self.sources: dict[str, dict[str, Any]] = {}
        self.data: dict[str, bytes] = {}
        self.recorded: dict[str, str] = {}

    @property
    def rights(self) -> RightsPolicy:
        return RightsPolicy(self.document, ReviewLedger(people(self.document).document))

    def gate(self, audience: str = "operator", as_of: str = AS_OF) -> Gate:
        rights = self.rights
        return Gate(rights, rights.revision, audience, as_of)

    def add(
        self,
        name: str,
        data: bytes,
        *,
        recorded_at: str = T0,
        purposes: tuple[str, ...] = ("research_answer",),
        admit: bool = True,
        audience: str = "operator",
        metadata: Metadata = _EMPTY_METADATA,
        **changes: Any,
    ) -> tuple[str, ...]:
        """List a source and index it. Returns why anything was left out."""
        self.sources[name] = source(name, data, **changes)
        self.data[name] = data
        self.recorded[name] = recorded_at
        if not admit:
            return ()
        return self.store.admit(
            SourceRef.from_dict(self.sources[name]),
            lambda: data,
            self.gate(audience),
            recorded_at=recorded_at,
            purposes=purposes,
            metadata=metadata,
        )

    def ref(self, name: str) -> SourceRef:
        return SourceRef.from_dict(self.sources[name])

    def task_document(self, *names: str, **changes: Any) -> dict[str, Any]:
        return {
            "schema_version": "1.0",
            "task_id": "synthetic-search",
            "project": "onconsensus",
            "actor_role": "operator",
            "purpose": "research_answer",
            "subject": {"kind": "claim", "id": "one-leader-rate"},
            "as_of": AS_OF,
            "source_refs": [self.sources[name] for name in names or self.sources],
            "policy_revision": self.rights.revision,
            "budget": {
                "max_wall_ms": 1000,
                "max_tokens": 0,
                "max_cost_microusd": 0,
                "max_tool_calls": 1,
            },
            "requested_tools": ["retrieve"],
        } | changes

    def task(self, *names: str, **changes: Any) -> Task:
        return Task.from_dict(self.task_document(*names, **changes), known_tools=known_tools())

    def retriever(self, **members: Any) -> LocalRetriever:
        return LocalRetriever(self.store, self.rights, **members)


def library(store: Store | None = None) -> Library:
    made = Library(store)
    made.add("lease", LEASE)
    made.add("clock", CLOCK)
    return made


def disputed(made: Library) -> Graph:
    """`lease` supports a claim that `clock` speaks against."""
    graph = Graph().claim()
    graph.evidence("run-a", source=made.sources["lease"])
    graph.link("run-a", "supports", "one-leader-rate")
    graph.evidence("run-c", T1, finding="negative", source=made.sources["clock"])
    return graph.link("run-c", "contradicts", "one-leader-rate", T1)


def committed() -> dict[str, dict[str, bytes]]:
    answered, missing = library(), library()
    missing.sources["clock"]["revision"] = "fixture:other"
    del missing.sources["lease"]
    found = {}
    for name, made in (("answered", answered), ("stale", missing)):
        documents = {
            "task.json": made.task_document(),
            "policy.json": made.document,
            "reviews.json": people(made.document).document,
            "graph.json": disputed(answered).document,
            "catalog.json": {
                "schema_version": "1.0",
                "documents": [
                    {
                        "source_id": key,
                        "recorded_at": made.recorded[key],
                        "purposes": ["research_answer"],
                    }
                    for key in made.sources
                ],
            },
        }
        files = {file: pretty(value).encode() for file, value in documents.items()}
        for key, item in made.sources.items():
            files[f"sources/{item['path']}"] = made.data[key]
        found[name] = files
    return found


if __name__ == "__main__":
    for bundle, files in committed().items():
        oc_testing.write_tree(oc_testing.FIXTURES / "retrieval" / bundle, files)
