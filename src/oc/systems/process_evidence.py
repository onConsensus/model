"""Verify the exact, permitted machine-readable evidence for a rule in force."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from oc.core.canonical import digest_bytes, loads
from oc.core.contracts import SourceRef, check_version, parse_time
from oc.core.errors import OcError, Reason
from oc.core.interfaces import Action, RightsEvaluator, RightsResult, SourceResolver
from oc.core.paths import line_span, read_verified
from oc.core.schema import validate
from oc.systems.evidence import Citation, Register
from oc.systems.process import assess
from oc.systems.reasons import SystemsReason as R

CONTRACT = "v1/systems/governance_attestation.schema.json"


@dataclass(frozen=True, slots=True)
class LocalSnapshots:
    root: Path

    def read(self, source: SourceRef) -> bytes:
        return read_verified(self.root, f"{source.repository}/{source.path}", source.digest)


@dataclass(frozen=True, slots=True)
class ProcessAccess:
    rights: RightsEvaluator
    resolver: SourceResolver
    audience: str
    as_of: str
    policy_revision: str

    def read(self, source: SourceRef, citation: Citation) -> tuple[bytes, tuple[str, ...]]:
        now = parse_time(self.as_of)
        if source.project != "onconsensus" or source.sensitivity != "public":
            raise OcError(Reason.RIGHTS_DENIED, "expected public onConsensus process evidence")
        receipts = []
        # The resolver consumes the full file even though only one span is returned.
        for span in (None, citation.locator):
            decision = self.rights.evaluate(
                source,
                span,
                Action.RETRIEVE_LOCAL,
                self.audience,
                self.as_of,
                self.policy_revision,
            )
            if decision.result == RightsResult.DENY:
                raise OcError(Reason.RIGHTS_DENIED, "access to process evidence denied")
            if (
                decision.result != RightsResult.ALLOW
                or decision.policy_revision != self.policy_revision
                or (decision.expires is not None and parse_time(decision.expires) <= now)
            ):
                raise OcError(Reason.RIGHTS_UNKNOWN, "current permission is unresolved")
            receipts.append(decision.decision_digest)
        data = self.resolver.read(source)
        if digest_bytes(data) != source.digest:
            raise OcError(Reason.DIGEST_MISMATCH, "pinned process evidence differs")
        locator = citation.locator
        found = line_span(data, locator.start_line, locator.end_line)
        if digest_bytes(found) != locator.span_digest:
            raise OcError(Reason.DIGEST_MISMATCH, "pinned process locator differs")
        return found, tuple(receipts)


def _check_bound(
    citations: Sequence[Mapping[str, Any]],
    register: Register,
    access: ProcessAccess,
    expected: Mapping[str, Any],
) -> list[dict[str, Any]]:
    verified = []
    for citation in dict.fromkeys(register.check(citations, "/citations")):
        entry = register.entries[citation.source_id]
        source = entry.source
        data, rights = access.read(source, citation)
        if entry.role not in ("PRIMARY", "EVIDENCE") or not data.lstrip().startswith(b"{"):
            continue  # Context may accompany a primary or recorded structured witness.
        witness = loads(data)
        check_version(witness)
        validate(witness, CONTRACT)
        if witness != expected:
            raise OcError(
                R.SYSTEMS_PROCESS_EVIDENCE_CONFLICT, "structured witness disagrees with the record"
            )
        verified.append(
            {
                "source": source.to_dict(),
                "locator": citation.locator.to_dict(),
                "evidence_kind": witness["kind"],
                "rights_decisions": list(rights),
            }
        )
    if not verified:
        raise OcError(R.SYSTEMS_PROCESS_BINDING_MISSING, "no structured witness binds these fields")
    return verified


def verify_rule(
    record: Any,
    register: Register,
    evidence_digest: str,
    access: ProcessAccess,
) -> dict[str, Any]:
    """Resolve adoption and rule selection only with exact structured witnesses."""
    described = assess(record, register)
    result: dict[str, Any] = {
        "schema_version": "1.0",
        "status": "NO_DECISION",
        "record_digest": described["record_digest"],
        "evidence_digest": register.digest,
        "policy_revision": access.policy_revision,
        "as_of": access.as_of,
        "verified_adoption_at": None,
        "verified_rule_version": None,
        "reason_codes": [],
        "verified_sources": [],
    }
    if evidence_digest != register.digest:
        return result | {"reason_codes": [Reason.EVIDENCE_STALE.value]}
    selected = described["rule_version_at_decision"]
    if selected is None:
        return result | {"reason_codes": described["reason_codes"]}
    at = record["decided_at"]
    if parse_time(at) > parse_time(access.as_of):
        return result | {"reason_codes": [R.SYSTEMS_ADOPTION_AFTER_CUTOFF.value]}
    rule = next(row for row in record["rule_versions"] if row["rule_version"] == selected)
    base = {"schema_version": "1.0", "record_id": record["record_id"], "rule_version": selected}
    adoption_citations = [
        cite for event in described["adoption_citations"] for cite in event["citations"]
    ]
    try:
        adoption = _check_bound(
            adoption_citations,
            register,
            access,
            base | {"kind": "ADOPTION", "adopted_at": at},
        )
        rule_evidence = _check_bound(
            rule["citations"],
            register,
            access,
            base
            | {
                "kind": "RULE_VERSION",
                "in_force_from": rule["in_force_from"],
                "in_force_until": rule["in_force_until"],
            },
        )
    except OcError as error:
        return result | {"reason_codes": [str(error.code)]}
    return result | {
        "status": "VERIFIED_RECORD_BINDING",
        "verified_adoption_at": at,
        "verified_rule_version": selected,
        "verified_sources": adoption + rule_evidence,
        "scope": "Exact permitted records and dates. Institutional interpretation requires review.",
    }
