"""What each area offers the others.

These protocols let areas be built in parallel. An implementation lives in its
owner's package; consumers accept the protocol and are tested with the
synthetic versions in `oc.core.offline`. Shared rules:

- A missing answer is UNKNOWN or an OcError, never a default ALLOW or an empty
  success.
- Every time-dependent method takes `as_of`. No implementation reads the clock.
- Ask RightsEvaluator before reading, ranking, logging or forwarding content.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from oc.core.contracts import Locator, SourceRef, Task


class Action(StrEnum):
    """Uses that need separate permission. Permission for one implies no other."""

    ACQUIRE = "acquire"
    STORE = "store"
    INDEX = "index"
    EMBED = "embed"
    RETRIEVE_LOCAL = "retrieve_local"
    TRANSFER_HOSTED = "transfer_hosted"
    COMMERCIAL_REUSE = "commercial_reuse"
    TRAIN = "train"
    REDISTRIBUTE = "redistribute"


class RightsResult(StrEnum):
    ALLOW = "ALLOW"
    DENY = "DENY"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True, slots=True)
class RightsDecision:
    """`clause`, `holder` and `expires` are None when the rule names none."""

    result: RightsResult
    policy_revision: str
    decision_digest: str
    clause: str | None = None
    holder: str | None = None
    expires: str | None = None


@runtime_checkable
class RightsEvaluator(Protocol):
    """Owner: rights (#5)."""

    def evaluate(
        self,
        subject: SourceRef,
        span: Locator | None,
        action: Action,
        audience: str,
        as_of: str,
        policy_revision: str,
    ) -> RightsDecision: ...


@runtime_checkable
class SourceResolver(Protocol):
    """Owner: core. Returns bytes only if they match the reference's digest."""

    def read(self, source: SourceRef) -> bytes: ...


@dataclass(frozen=True, slots=True)
class ClaimSupport:
    basis: str
    source_id: str
    locator: Locator


@dataclass(frozen=True, slots=True)
class ClaimView:
    """A claim as it stood at `as_of`. `state` is active, disputed or withdrawn."""

    claim_id: str
    statement: str
    state: str
    valid_until: str
    support: tuple[ClaimSupport, ...]
    record_source_id: str


@runtime_checkable
class ClaimStore(Protocol):
    """Owner: claims (#7). Raises CLAIM_UNKNOWN rather than returning None."""

    def claim(self, claim_id: str, as_of: str) -> ClaimView: ...


@dataclass(frozen=True, slots=True)
class HumanDecision:
    """A pointer to a recorded human decision. Core never creates one."""

    receipt_digest: str
    subject_digest: str
    decision_type: str
    role: str
    identity_ref: str
    decided_at: str
    expires: str | None


@runtime_checkable
class ReviewRegistry(Protocol):
    """Owner: review (#6). Returns only decisions that apply to this exact digest."""

    def decisions(self, subject_digest: str, as_of: str) -> Sequence[HumanDecision]: ...


@dataclass(frozen=True, slots=True)
class IndexedFile:
    path: str
    blob_digest: str
    kind: str


@dataclass(frozen=True, slots=True)
class Edge:
    """`source` depends on `target`. `resolved` is False for a dynamic reference."""

    source: str
    target: str
    relation: str
    line: int
    resolved: bool = True


@runtime_checkable
class RepositoryIndex(Protocol):
    """Owner: index (#4). One index describes exactly one revision."""

    @property
    def revision(self) -> str: ...

    def files(self) -> Sequence[IndexedFile]: ...

    def edges(self) -> Sequence[Edge]: ...

    def read(self, path: str) -> bytes: ...


@dataclass(frozen=True, slots=True)
class RetrievalHit:
    source: SourceRef
    locator: Locator
    rank: int


@dataclass(frozen=True, slots=True)
class RetrievalResult:
    """`exclusion_codes` never carries titles, paths or counts of blocked records."""

    hits: tuple[RetrievalHit, ...]
    exclusion_codes: tuple[str, ...]
    generation: str


@runtime_checkable
class Retriever(Protocol):
    """Owner: retrieval (#14). Filters by rights before ranking."""

    def retrieve(self, task: Task, query: str, limit: int) -> RetrievalResult: ...


@runtime_checkable
class EventSink(Protocol):
    """Owner: operations (#27). Events carry digests and codes, never content."""

    def record(self, event: Mapping[str, Any]) -> None: ...


@dataclass(frozen=True, slots=True)
class CaseResult:
    case_id: str
    family: str
    outcome: str
    reason_codes: tuple[str, ...]


@runtime_checkable
class CaseScorer(Protocol):
    """Owner: evaluation (#10). Scores a receipt against a development case."""

    def score(self, case_id: str, receipt: Mapping[str, Any]) -> CaseResult: ...
