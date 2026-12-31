"""Policy checks for the bytes consumed by cryptographic evidence readers."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from oc.core.canonical import digest_bytes
from oc.core.contracts import Locator, SourceRef, parse_time
from oc.core.errors import OcError, Reason
from oc.core.interfaces import Action, ReviewRegistry, RightsEvaluator, RightsResult, SourceResolver
from oc.core.paths import line_span, read_verified


@dataclass(frozen=True, slots=True)
class EvidenceAccess:
    policy: RightsEvaluator
    resolver: SourceResolver
    audience: str
    as_of: str
    revision: str
    reviews: ReviewRegistry | None = None

    def read(self, source: SourceRef, span: Locator | None = None) -> tuple[bytes, tuple[str, ...]]:
        now = parse_time(self.as_of)
        if source.project != "onconsensus" or source.sensitivity != "public":
            raise OcError(Reason.RIGHTS_DENIED, "expected public onConsensus evidence")
        decisions = []
        # The resolver consumes the whole file even when only a cited span is needed.
        for locator in (None,) if span is None else (None, span):
            decision = self.policy.evaluate(
                source, locator, Action.RETRIEVE_LOCAL, self.audience, self.as_of, self.revision
            )
            if decision.result == RightsResult.DENY:
                raise OcError(Reason.RIGHTS_DENIED, "access to crypto evidence denied")
            if (
                decision.result != RightsResult.ALLOW
                or decision.policy_revision != self.revision
                or (decision.expires is not None and parse_time(decision.expires) <= now)
            ):
                raise OcError(Reason.RIGHTS_UNKNOWN, "current permission is unresolved")
            decisions.append(decision.decision_digest)
        data = self.resolver.read(source)
        if digest_bytes(data) != source.digest:
            raise OcError(Reason.DIGEST_MISMATCH, "crypto evidence differs from its reference")
        if span is not None:
            data = line_span(data, span.start_line, span.end_line)
            if digest_bytes(data) != span.span_digest:
                raise OcError(Reason.DIGEST_MISMATCH, "cited lines differ from their reference")
        return data, tuple(decisions)


@dataclass(frozen=True, slots=True)
class LocalSources:
    """Authorized snapshots arranged by repository under a caller-selected root."""

    root: Path

    def read(self, source: SourceRef) -> bytes:
        return read_verified(self.root, f"{source.repository}/{source.path}", source.digest)
