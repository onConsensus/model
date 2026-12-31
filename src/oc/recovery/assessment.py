"""Private reconciliation assessments and a redacted coverage report."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from oc.recovery.reasons import RecoveryReason as R
from oc.recovery.records import Domain

_EVIDENCE_GAPS = {
    R.RECOVERY_EVIDENCE_MISSING,
    R.RECOVERY_EVIDENCE_ORPHAN,
    R.RECOVERY_EVIDENCE_OWNER_MISMATCH,
    R.RECOVERY_TARGET_PENDING,
}


def assess_row(row: Mapping[str, Any]) -> dict[str, Any]:
    meta = (
        row.get("historical_study")
        or row.get("research_resource")
        or row.get("scientific_evidence")
    )
    source = meta["source"] if meta else {}
    codes = set(row["reason_codes"])
    if codes & {R.RECOVERY_SOURCE_URL_INVALID, R.RECOVERY_SOURCE_DIGEST_INVALID}:
        quality = "INVALID_DECLARATION"
    elif not row["source_key"]:
        quality = "MISSING_PIN"
    else:
        quality = "DECLARED_UNVERIFIED"
    if codes & _EVIDENCE_GAPS:
        evidence = "UNRESOLVED"
    elif row["evidence_ids"] or row["resource_id"]:
        evidence = "LINKED_UNVERIFIED"
    else:
        evidence = "NO_LINKS"
    return {
        "source_quality": quality,
        "evidence_completeness": evidence,
        "source_digest_declared": bool(source.get("declared_digest")),
        "quarantine": sorted(
            codes
            | {
                code
                for use in row["readiness"].values()
                for code in use["reason_codes"]
                if code != R.RECOVERY_ALREADY_KNOWN
            }
        ),
    }


def coverage(report: Mapping[str, Any]) -> dict[str, Any]:
    """Counts contain no row names. Verification remains unknown for offline exports."""
    domains: dict[str, set[str]] = {domain.value: set() for domain in Domain}
    unclassified = set()
    quality: Counter[str] = Counter()
    completeness: Counter[str] = Counter()
    issues: Counter[str] = Counter(report["register_codes"])
    sources: set[str] = set()
    for row in report["rows"]:
        assessed = row.get("assessment") or assess_row(row)
        quality[assessed["source_quality"]] += 1
        completeness[assessed["evidence_completeness"]] += 1
        issues.update(assessed["quarantine"])
        if row["disposition"] not in {"candidate", "duplicate"} or not row["source_key"]:
            continue
        key = row["source_key"]
        sources.add(key)
        meta = (
            row.get("historical_study")
            or row.get("research_resource")
            or row.get("scientific_evidence")
        )
        labels = meta["domains"] if meta else ()
        if not labels:
            unclassified.add(key)
        for label in labels:
            domains[label].add(key)
    return {
        "status": "NO_DECISION",
        "declared_sources": len(sources),
        "unclassified_sources": len(unclassified - set().union(*domains.values())),
        "verified_sources": None,
        "domains": [
            {
                "domain": domain,
                "declared_sources": len(keys),
                "verified_sources": None,
                "coverage": "VERIFICATION_MISSING" if keys else "NO_DECLARED_SOURCE",
            }
            for domain, keys in sorted(domains.items())
        ],
        "source_quality": dict(sorted(quality.items())),
        "evidence_completeness": dict(sorted(completeness.items())),
        "quarantine_counts": dict(sorted(issues.items())),
    }


def sync_plan(
    report: Mapping[str, Any],
    history: Sequence[Mapping[str, Any]],
    *,
    migrated: bool = False,
) -> dict[str, Any]:
    """Describe changes in one pinned export against the latest eligible observation."""
    latest = history[-1]["source"]["exported_at"] if history else None
    tied = [item for item in history if item["source"]["exported_at"] == latest]
    if report["status"] != "DRY_RUN" or len({item["batch_key"] for item in tied}) > 1:
        return {"status": "NO_DECISION", "previous_batch_key": None, "actions": [], "counts": {}}
    prior = tied[-1] if tied else None

    # Prefer the conservative outcome when one identifier has multiple rows.
    def index(rows: Sequence[Mapping[str, Any]]) -> dict[tuple[str, str], Mapping[str, Any]]:
        recorded = {}
        for row in rows:
            if row["record_id"] and row["disposition"] != "rejected":
                key = (row["tab"], row["record_id"])
                if key not in recorded or row["disposition"] == "pending":
                    recorded[key] = row
        return recorded

    current = index(report["rows"])
    before = index(prior["rows"]) if prior else {}
    actions = []
    for tab, name in sorted(current.keys() | before.keys()):
        old, new = before.get((tab, name)), current.get((tab, name))
        digest_field = (
            "mapped_digest"
            if migrated and old and new and old.get("mapped_digest") and new.get("mapped_digest")
            else "raw_digest"
        )
        if new is None:
            action = "UNOBSERVED"
        elif new["disposition"] == "pending":
            action = "REVIEW"
        elif old is None:
            action = "ALREADY_OBSERVED" if new["disposition"] == "duplicate" else "NEW_CANDIDATE"
        elif old[digest_field] == new[digest_field]:
            action = "UNCHANGED"
        else:
            action = "REVIEW"
        actions.append(
            {
                "tab": tab,
                "record_id": name,
                "action": action,
                "before": old["raw_digest"] if old else None,
                "after": new["raw_digest"] if new else None,
            }
        )
    return {
        "status": "PROPOSED",
        "previous_batch_key": prior["batch_key"] if prior else None,
        "actions": actions,
        "counts": dict(sorted(Counter(item["action"] for item in actions).items())),
    }
