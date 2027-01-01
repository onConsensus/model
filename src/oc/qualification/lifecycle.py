"""Metadata-only reassessment for a changed or expired frozen candidate."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from typing import Any

from oc.core.contracts import SCHEMA_VERSION, parse_time
from oc.core.errors import OcError
from oc.evaluation.taxonomy import FAMILIES
from oc.qualification.documents import check_seal, load_document, seal
from oc.qualification.reasons import QualificationReason as R


def expiry(
    spec: Mapping[str, Any],
    as_of: str,
    *,
    finished_at: str | None = None,
) -> bool:
    now = parse_time(as_of)
    return now >= parse_time(spec["valid_until"]) or (
        finished_at is not None
        and now - parse_time(finished_at) >= timedelta(days=spec["max_result_age_days"])
    )


def reassessment(
    frozen: Any, current: Mapping[str, Any] | None, as_of: str, *,
    protocol: Any = None, spec: Any = None, previous_run: Any = None,
) -> dict[str, Any]:  # fmt: skip
    """Plan a fresh independent regression review after protected changes."""
    check_seal("freeze", frozen)
    parse_time(as_of)
    original = frozen["components"]
    changed: list[str] = []
    if current is not None:
        if not isinstance(current, Mapping):
            raise OcError(R.QUALIFICATION_DOCUMENT_INVALID, "current components must be a mapping")
        load_document(dict(frozen) | {"components": dict(current)}, "freeze")
        changed = sorted(
            key
            for key in original.keys() | current.keys()
            if key not in original or key not in current or current[key] != original[key]
        )
    reasons: set[str] = set()
    trustworthy = protocol is not None and spec is not None and current is not None
    expired = False
    if changed:
        reasons.add(R.QUALIFICATION_CANDIDATE_CHANGED)
    if trustworthy:
        check_seal("protocol", protocol)
        check_seal("evaluator_spec", spec)
        trustworthy = (
            original.get("protocol") == protocol["protocol_digest"]
            and protocol.get("evaluator_spec_digest") == spec["evaluator_spec_digest"]
            and parse_time(frozen["frozen_on"]) <= parse_time(as_of)
        )
        if previous_run is not None:
            check_seal("run", previous_run)
            trustworthy &= previous_run["freeze_digest"] == frozen["freeze_digest"] and parse_time(
                frozen["frozen_on"]
            ) <= parse_time(previous_run["started_at"]) <= parse_time(
                previous_run["finished_at"]
            ) <= parse_time(as_of)
        if trustworthy:
            expired = expiry(
                spec, as_of, finished_at=previous_run["finished_at"] if previous_run else None
            )
    if not trustworthy:
        reasons.add(R.QUALIFICATION_EXECUTION_EVIDENCE_MISSING)
    if expired:
        reasons.add(R.QUALIFICATION_EXPIRED)
    retest = bool(changed or expired)
    return seal("reassessment", {
        "schema_version": SCHEMA_VERSION, "as_of": as_of, "freeze_digest": frozen["freeze_digest"],
        "status": "STALE" if retest else "CURRENT_COMPONENTS" if trustworthy else "PENDING",
        "changed_components": changed, "reason_codes": sorted(reasons),
        "retest_families": sorted(FAMILIES) if retest else [],
        "fresh_split_required": retest,
        "reviewer_action": "freeze_and_authorize_retest" if retest else "review_current_evidence",
        "grants_qualification": False,
    })  # fmt: skip
