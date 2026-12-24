"""Builds synthetic review ledgers. Every person, link and digest here is invented.

Run `python tests/review/ledgers.py` to rewrite the committed fixtures.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import oc_testing
from oc.core.canonical import digest_bytes, pretty
from oc.review.ledger import append, new_ledger
from oc.review.policy import DECISIONS, consent_statement

T0 = "2026-01-01T00:00:00Z"
T1 = "2026-01-02T00:00:00Z"
T2 = "2026-01-03T00:00:00Z"
AS_OF = "2026-01-15T12:00:00Z"
SUBJECT = digest_bytes(b"synthetic subject, revision 1")
CHANGED = digest_bytes(b"synthetic subject, revision 2")
RUN_A = digest_bytes(b"synthetic run A")
RUN_B = digest_bytes(b"synthetic run B")

PEOPLE = {
    "fixture-owner": ["editor", "release_owner"],
    "fixture-operator": ["operator", "verifier"],
    "fixture-verifier": ["verifier"],
    "fixture-scientist": ["scientific_reviewer"],
}
REQUIRED = ["editorial_acceptance", "replication_confirmation", "scientific_review"]


class Ledger:
    """A small builder around the public `append`."""

    def __init__(self) -> None:
        self.document = new_ledger()

    def add(self, entry: str, at: str = T0, /, **body: Any) -> Ledger:
        self.document = append(self.document, entry, at, body)
        return self

    def person(self, name: str, *capabilities: str, at: str = T0, **changes: Any) -> Ledger:
        body = {"kind": "human", "controller": name, "capabilities": list(capabilities)}
        return self.add("identity", at, identity_ref=name, **(body | changes))

    def subject(self, digest: str = SUBJECT, at: str = T0, *required: str) -> Ledger:
        return self.add(
            "subject", at, subject_id="synthetic-study", digest=digest, required=list(required)
        )

    def contribution(
        self, name: str, part: str, *evidence: str, digest: str = SUBJECT, at: str = T0
    ) -> Ledger:
        return self.add(
            "contribution",
            at,
            subject_digest=digest,
            identity_ref=name,
            part=part,
            evidence=list(evidence),
        )

    def assign(self, name: str, decision_type: str, at: str = T0) -> Ledger:
        return self.add(
            "assignment",
            at,
            assignment_id=f"{name}-{decision_type}".replace("_", "-"),
            subject_digest=SUBJECT,
            decision_type=decision_type,
            identity_ref=name,
        )

    def decide(self, name: str, decision_type: str, at: str = T1, **changes: Any) -> Ledger:
        return self.add("receipt", at, **receipt(name, decision_type, at, **changes))


def receipt(name: str, decision_type: str, at: str = T1, **changes: Any) -> dict[str, Any]:
    outcome = changes.get("outcome", "APPROVE")
    subject = changes.get("subject_digest", SUBJECT)
    source = {
        "permalink": "https://example.invalid/comment/1",
        "posted_by": name,
        "author_type": "user",
        "edited": False,
        "statement": consent_statement(outcome, decision_type, subject),
    } | changes.pop("source", {})
    return {
        "receipt_id": f"{name}-{decision_type}-{at[8:10]}".replace("_", "-"),
        "subject_digest": subject,
        "decision_type": decision_type,
        "outcome": outcome,
        "identity_ref": name,
        "role": sorted(DECISIONS[decision_type].roles)[0],
        "decided_at": at,
        "expires": None,
        "source": source,
        "evidence": [],
        "conflicts": [],
        "supersedes": None,
    } | changes


def study() -> Ledger:
    """An AI-drafted study that one person controls and another ran."""
    ledger = Ledger()
    for name, capabilities in PEOPLE.items():
        ledger.person(name, *capabilities)
    ledger.person("fixture-ai", kind="ai", controller="fixture-owner")
    ledger.person("fixture-bot", kind="bot", controller="fixture-owner")
    ledger.subject(SUBJECT, T0, *REQUIRED)
    ledger.contribution("fixture-ai", "author")
    return ledger.contribution("fixture-operator", "operator", RUN_A)


def committed() -> dict[str, dict[str, bytes]]:
    pending = study()
    complete = Ledger()
    for name, capabilities in PEOPLE.items():
        complete.person(name, *capabilities)
    complete.person("fixture-author", "author")
    complete.subject(SUBJECT, T0, *REQUIRED)
    complete.contribution("fixture-author", "author")
    complete.contribution("fixture-operator", "operator", RUN_A)
    complete.assign("fixture-scientist", "scientific_review")
    complete.assign("fixture-verifier", "replication_confirmation")
    complete.decide("fixture-owner", "editorial_acceptance")
    complete.decide("fixture-scientist", "scientific_review")
    complete.decide("fixture-verifier", "replication_confirmation", evidence=[RUN_B])
    return {
        "pending": {"reviews.json": pretty(pending.document).encode()},
        "complete": {"reviews.json": pretty(complete.document).encode()},
    }


if __name__ == "__main__":
    for bundle, files in committed().items():
        oc_testing.write_tree(oc_testing.FIXTURES / "review" / bundle, files)
