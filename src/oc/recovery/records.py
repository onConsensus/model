"""Private, typed metadata from a register export."""

from __future__ import annotations

import re
import unicodedata
from enum import StrEnum
from typing import Literal, TypedDict

from oc.recovery.reasons import RecoveryReason as R


class Domain(StrEnum):
    AI = "ai"
    CRYPTOGRAPHY = "cryptography"
    GOVERNANCE = "governance"
    MATHEMATICS = "mathematics"
    CONSENSUS = "consensus"
    DISTRIBUTED_SYSTEMS = "distributed_systems"


_TERMS = {
    Domain.AI: (
        "artificial intelligence",
        "machine learning",
        "language model",
        "language models",
        "llm",
        "llms",
        "neural network",
        "neural networks",
        "supervised learning",
    ),
    Domain.CRYPTOGRAPHY: (
        "cryptography",
        "digital signature",
        "digital signatures",
        "merkle tree",
        "authenticated encryption",
        "public key",
        "zero knowledge",
        "threshold signature",
    ),
    Domain.GOVERNANCE: (
        "governance",
        "charter",
        "bylaws",
        "voting power",
        "deliberation",
        "sortition",
    ),
    Domain.MATHEMATICS: (
        "mathematics",
        "combinatorics",
        "probability",
        "linear algebra",
        "graph theory",
        "formal proof",
    ),
    Domain.CONSENSUS: (
        "consensus",
        "quorum",
        "quorums",
        "raft",
        "paxos",
        "atomic broadcast",
        "byzantine fault tolerance",
    ),
    Domain.DISTRIBUTED_SYSTEMS: (
        "distributed system",
        "distributed systems",
        "replicated log",
        "network partition",
        "vector clock",
        "causal consistency",
    ),
}


def classify(*fields: str, topics: str = "") -> list[Domain]:
    """Label exact terms in supplied metadata. An empty list means unclassified."""
    documents = [
        " "
        + " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", field).casefold()))
        + " "
        for field in (*fields, topics)
    ]
    return sorted(
        domain
        for domain, terms in _TERMS.items()
        if any(f" {term} " in document for term in terms for document in documents)
        or (
            domain is Domain.AI
            and "ai" in {word.strip().casefold() for word in re.split(r"[,;\n]", topics)}
        )
    )


class SourceProvenance(TypedDict):
    url: str | None
    revision: str | None
    declared_digest: str | None


class RecordDetails(TypedDict):
    source: SourceProvenance
    domains: list[Domain]
    result: str


class ResearchResource(RecordDetails):
    title: str
    statement: str


class HistoricalStudy(ResearchResource):
    evidence_ids: list[str]


class ScientificEvidence(RecordDetails):
    resource_id: str | None


class PurposeReadiness(TypedDict):
    status: Literal["BLOCKED"]
    reason_codes: list[str]


class Readiness(TypedDict):
    retrieval: PurposeReadiness
    training: PurposeReadiness


def readiness(register_verified: bool, disposition: str) -> Readiness:
    """Recovery alone cannot supply readback, verify sources or grant rights."""
    codes = {R.RECOVERY_READBACK_UNVERIFIED, R.RECOVERY_SOURCE_UNVERIFIED}
    if not register_verified:
        codes.add(R.RECOVERY_REGISTER_UNCONFIRMED)
    if disposition in {"pending", "rejected"}:
        codes.add(R.RECOVERY_QUARANTINED)
    elif disposition == "duplicate":
        codes.add(R.RECOVERY_ALREADY_KNOWN)
    return {
        "retrieval": {
            "status": "BLOCKED",
            "reason_codes": sorted(codes | {R.RECOVERY_RETRIEVAL_RIGHTS_UNVERIFIED}),
        },
        "training": {
            "status": "BLOCKED",
            "reason_codes": sorted(codes | {R.RECOVERY_TRAINING_RIGHTS_UNVERIFIED}),
        },
    }
