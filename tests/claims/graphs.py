"""Builds synthetic claim graphs. Every result, person and package is invented.

Run `python tests/claims/graphs.py` to rewrite the committed fixtures.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import oc_testing
from oc.claims.graph import (
    ClaimLog,
    append,
    assumption_digest,
    claim_digest,
    evidence_digest,
    new_graph,
)
from oc.claims.trace import ClaimGraph, Terms
from oc.core.canonical import digest_bytes, pretty
from oc.review.ledger import ReviewLedger, receipt_digest
from oc.rights.policy import RightsPolicy, instrument_subject
from review.ledgers import Ledger, receipt

T0 = "2026-01-01T00:00:00Z"
T1 = "2026-01-02T00:00:00Z"
T2 = "2026-01-03T00:00:00Z"
AS_OF = "2026-01-15T12:00:00Z"
FAR = "2026-07-01T00:00:00Z"
REPOSITORY = "onConsensus/synthetic"
REVISION = "fixture:claims-v1"
CLAIM_ID = "one-leader-rate"


def source(name: str, kind: str = "evidence_package", path: str | None = None) -> dict[str, Any]:
    return {
        "source_id": name,
        "project": "onconsensus",
        "kind": kind,
        "repository": REPOSITORY,
        "revision": REVISION,
        "path": path or f"open/{name}.json",
        "digest": digest_bytes(b"synthetic " + name.encode()),
        "sensitivity": "public",
    }


def claim(claim_id: str = CLAIM_ID, **changes: Any) -> dict[str, Any]:
    return {
        "claim_id": claim_id,
        "revision": 1,
        "previous_revision": None,
        "nature": "observation",
        "statement": "95 percent of 40 simulated runs kept one leader.",
        "subject": {"type": "protocol", "id": "synthetic-protocol"},
        "predicate": "kept one leader in",
        "object": {"type": "proportion", "value": "95", "unit": "percent"},
        "qualifier": "without message loss",
        "population_id": "forty-runs",
        "setting": "simulation",
        "denominator": {"value": 40, "of": "simulated runs"},
        "assumptions": [
            {"assumption_id": "clocks", "statement": "Clocks do not drift.", "state": "tested"}
        ],
        "uncertainty": {"lower": "83.1", "upper": "99.4", "method": "synthetic interval"},
        "sources": [
            {
                "source": source("run-a"),
                "basis": "MEASURED",
                "locator": {
                    "start_line": 1,
                    "end_line": 2,
                    "span_digest": digest_bytes(b"synthetic lines"),
                },
            }
        ],
        "valid_from": T0,
        "valid_until": FAR,
    } | changes


def evidence(name: str, **changes: Any) -> dict[str, Any]:
    return {
        "evidence_id": name,
        "source": source(name),
        "package_id": f"package-{name}",
        "run_id": f"run-{name}",
        "operator_ref": f"operator-{name}",
        "result_digest": digest_bytes(b"synthetic result"),
        "setting": "simulation",
        "population_id": "forty-runs",
        "measurement": {"value": "95.0", "unit": "percent", "numerator": 38, "denominator": 40},
        "controls": "passed",
        "finding": "positive",
        "valid_until": FAR,
    } | changes


class Graph:
    """A builder that keeps the digest of each node under a short name."""

    def __init__(self) -> None:
        self.document = new_graph()
        self.digests: dict[str, str] = {}

    def add(self, entry: str, at: str = T0, /, **body: Any) -> Graph:
        self.document = append(self.document, entry, at, body)
        return self

    def claim(self, name: str = CLAIM_ID, at: str = T0, **changes: Any) -> Graph:
        body = claim(name, **changes)
        self.add("claim", at, **body)
        self.digests[name] = claim_digest(body)
        return self

    def evidence(self, name: str, at: str = T0, **changes: Any) -> Graph:
        body = evidence(name, **changes)
        self.add("evidence", at, **body)
        self.digests[name] = evidence_digest(body)
        return self

    def link(self, first: str, relation: str, last: str, at: str = T0) -> Graph:
        return self.add(
            "edge",
            at,
            relation=relation,
            source=self.digests[first],
            target=self.digests[last],
        )

    def status(self, name: str, state: str, at: str = T1, receipt: str | None = None) -> Graph:
        return self.add(
            "status",
            at,
            target=self.digests[name],
            state=state,
            reason_code="SYNTHETIC_REASON",
            receipt=receipt,
        )


class DocumentedGraph(Graph):
    """Claim fixtures with pinned measurements and documented premises."""

    def evidence(self, name: str, at: str = T0, **changes: Any) -> Graph:
        metadata = {
            "locator": {
                "start_line": 1,
                "end_line": 2,
                "span_digest": digest_bytes(
                    b"synthetic lines"
                    if name == "run-a"
                    else f"synthetic lines for {name}".encode()
                ),
            },
            "assumptions_tested": [assumption_digest(item) for item in claim()["assumptions"]],
        }
        return super().evidence(name, at, **(metadata | changes))


def supported(**changes: Any) -> Graph:
    """One claim, its evidence and an independent reproduction with the same digest."""
    graph = DocumentedGraph().claim(**changes).evidence("run-a").evidence("run-b")
    graph.link("run-a", "supports", CLAIM_ID)
    return graph.link("run-b", "reproduces", "run-a")


def policy() -> dict[str, Any]:
    """Allows local reading below `open/` and refuses it below `closed/`."""

    def terms(name: str, result: str) -> dict[str, Any]:
        return {
            "instrument_id": name,
            "title": f"Synthetic {name} terms",
            "holder": "Synthetic holder",
            "clause": f"synthetic clause, {name}",
            "permits": dict.fromkeys(
                ("acquire", "store", "index", "embed", "retrieve_local"), result
            ),
            "obligations": [],
        }

    def rule(name: str) -> dict[str, Any]:
        return {
            "rule_id": name,
            "paths": [f"{name}/**"],
            "except": [],
            "instruments": [name],
            "copy_depth": None,
        }

    return {
        "schema_version": "1.0",
        "project": "onconsensus",
        "issued_at": T0,
        "valid_until": "2027-01-01T00:00:00Z",
        "audiences": [
            {"audience": "operator", "max_sensitivity": "public"},
            {"audience": "editor", "max_sensitivity": "restricted"},
        ],
        "instruments": [terms("open", "ALLOW"), terms("closed", "DENY")],
        "scopes": [
            {
                "repository": REPOSITORY,
                "revisions": [REVISION],
                "min_sensitivity": "public",
                "rules": [rule("open"), rule("closed")],
                "spans": [],
            }
        ],
        "grants": [],
        "embargoes": [],
        "withdrawals": [],
    }


def people(document: dict[str, Any] | None = None) -> Ledger:
    """Invented reviewers, with the invented policy already confirmed."""
    ledger = Ledger()
    ledger.person("owner", "editor", "release_owner")
    ledger.person("author", "author")
    ledger.person("scientist", "scientific_reviewer")
    ledger.person("verifier", "verifier")
    for index, item in enumerate((document or policy())["instruments"]):
        ledger.decide(
            "owner",
            "rights_interpretation",
            T0,
            receipt_id=f"terms-{index}",
            subject_digest=instrument_subject(item),
        )
    return ledger


def decide(ledger: Ledger, name: str, kind: str, subject: str, at: str = T1, **changes: Any) -> str:
    """Record a decision, with its assignment if it needs one. Returns its digest."""
    if name != "owner":
        ledger.add(
            "assignment",
            at,
            assignment_id=f"{name}-{len(ledger.document['entries'])}",
            subject_digest=subject,
            decision_type=kind,
            identity_ref=name,
        )
    body = receipt(name, kind, at, subject_digest=subject, **changes)
    body["receipt_id"] = f"{name}-receipt-{len(ledger.document['entries'])}"
    ledger.add("receipt", at, **body)
    return receipt_digest(body)


def reviewed(graph: Graph, *names: str) -> Ledger:
    """Everyone required has approved each named claim."""
    ledger = people()
    for name in names or (CLAIM_ID,):
        subject = graph.digests[name]
        ledger.contribution("author", "author", digest=subject)
    for name in names or (CLAIM_ID,):
        subject = graph.digests[name]
        decide(ledger, "scientist", "scientific_review", subject)
        decide(
            ledger,
            "verifier",
            "replication_confirmation",
            subject,
            evidence=[digest_bytes(b"synthetic second run")],
        )
        decide(ledger, "owner", "editorial_acceptance", subject)
    return ledger


def reader(
    graph: Graph, ledger: Ledger | None = None, document: dict[str, Any] | None = None
) -> ClaimGraph:
    reviews = ReviewLedger((ledger or people(document)).document)
    rights = RightsPolicy(document or policy(), reviews)
    return ClaimGraph(ClaimLog(graph.document), reviews, Terms(rights, rights.revision))


def committed() -> dict[str, dict[str, bytes]]:
    complete = supported()
    disputed = supported()
    disputed.evidence("run-c", T1, finding="negative", controls="passed")
    disputed.link("run-c", "contradicts", CLAIM_ID, T1)
    found = {}
    for name, graph in (("supported", complete), ("disputed", disputed)):
        documents = {
            "graph.json": graph.document,
            "reviews.json": reviewed(graph).document,
            "policy.json": policy(),
        }
        found[name] = {file: pretty(value).encode() for file, value in documents.items()}
    return found


if __name__ == "__main__":
    for bundle, files in committed().items():
        oc_testing.write_tree(oc_testing.FIXTURES / "claims" / bundle, files)
