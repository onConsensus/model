"""Generate invented receipts, upstream records and an assessment for local replay."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import oc_testing
from claims import graphs
from oc.core.canonical import digest_bytes, pretty
from oc.editions.decisions import SnapshotRegistry
from oc.replication.assessment import assess
from oc.replication.protocol import protocol_digest
from oc.statistics.analysis import assess as statistics
from replication import attempts
from replication.chain import Chain

FIXTURE = oc_testing.FIXTURES / "replication-assurance" / "expected.json"
CLAIM = "fixture-share"


class Bundle:
    """One exact synthetic claim, its edition, and two recorded assessments."""

    def __init__(self) -> None:
        chain = Chain()
        recorded = chain.build()
        original = recorded["7-source"]
        request, allowed, attempt = chain.attempt(original, "assurance-repeat", 5)
        self.pair = attempts.Pair()
        self.pair.source, self.pair.request = original, request
        self.pair.attempt, self.pair.authorization = attempt, allowed
        self.edition = recorded["6-edition"]
        self.ledger = recorded["2-case-ledger"]
        method = self.ledger["plan_digest"]
        self.statistics = {
            "source": recorded["5-assessment"],
            "attempt": None,
        }
        # Reused analysis receipts with the same digest are not fresh evidence.
        # Keep the attempt's analysis tied to its own recorded input description.
        analysis = chain.analysis(5, method)
        analysis["observed"]["frame"] = "a separately invented sample of tosses"
        self.statistics["attempt"] = statistics(analysis)
        attempt["evidence"][-1] = self.statistics["attempt"]["assessment_digest"]
        for side, item in (("original", original), ("new", attempt)):
            item["provenance"] = {
                "method_digest": method,
                "implementation_revision": f"fixture:program-{side}",
                "environment_revision": f"fixture:environment-{side}",
                "dependencies": [{"kind": "runtime", "digest": attempts.digest("common runtime")}],
            }
        self.graph = graphs.Graph().claim(CLAIM)
        self.graph.evidence(
            "original",
            at="2026-01-11T00:00:00Z",
            run_id=original["environment"]["run_id"],
            operator_ref=original["operator"]["identity_ref"],
            result_digest=original["result_digest"],
            finding="inconclusive",
        ).link("original", "supports", CLAIM, "2026-01-11T00:00:00Z")
        self.protocol = {
            "schema_version": "1.0",
            "study": original["study"],
            "target": request["target"],
            "frozen_at": request["frozen_at"],
            "case_ledger_digest": self.ledger["ledger_digest"],
            "tolerances": request["tolerances"],
            "claim_id": CLAIM,
            "claim_digest": self.graph.digests[CLAIM],
            "edition_digest": self.edition["edition_digest"],
            "source_method_digest": method,
            "attempt_method_digest": method,
            "implementation_revision": attempt["provenance"]["implementation_revision"],
            "environment_revision": attempt["provenance"]["environment_revision"],
            "allow_exclusions": False,
        }
        self.freeze()

    def freeze(self) -> None:
        """Bind invented records. Never use to update an observed comparison."""
        self.pair.seal()
        self.protocol["target"] = self.pair.request["target"]
        self.pair.request["protocol_digest"] = protocol_digest(self.protocol)
        self.pair.seal()

    def assess(self, **overrides: Any) -> dict[str, Any]:
        args = {
            "protocol": self.protocol,
            "ledger": self.ledger,
            "edition": self.edition,
            "claim_graph": self.graph.document,
            "assessments": self.statistics,
            "as_of": attempts.AS_OF,
        } | overrides
        return assess(
            self.pair.source, self.pair.request, self.pair.attempt, self.pair.authorization, **args
        )

    def files(self) -> dict[str, bytes]:
        values = {
            "source": self.pair.source,
            "request": self.pair.request,
            "attempt": self.pair.attempt,
            "authorization": self.pair.authorization,
            "protocol": self.protocol,
            "ledger": self.ledger,
            "edition": self.edition,
            "claim-graph": self.graph.document,
            "assessments": self.statistics,
            "assessment": self.assess(),
        }
        return {f"{name}.json": pretty(value).encode() for name, value in values.items()}


def registry(report: dict[str, Any], **changes: Any) -> SnapshotRegistry:
    return SnapshotRegistry(
        {
            "schema_version": "1.0",
            "decisions": [attempts.confirmation(report) | changes],
        }
    )


def expected(bundle: Bundle) -> dict[str, Any]:
    value = bundle.assess()
    return {
        "description": "Invented receipts about an invented coin. No study was executed.",
        "inputs": {name: digest_bytes(raw) for name, raw in sorted(bundle.files().items())},
        "outcome": value["report"]["outcome"],
        "interpretation": value["interpretation"],
        "assessment_digest": value["assessment_digest"],
    }


if __name__ == "__main__":
    bundle = Bundle()
    if len(sys.argv) > 1:
        oc_testing.write_tree(Path(sys.argv[1]), bundle.files())
    else:
        oc_testing.write_tree(FIXTURE.parent, {FIXTURE.name: pretty(expected(bundle)).encode()})
