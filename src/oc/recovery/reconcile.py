"""Sort every row of an export into candidate, duplicate, pending or rejected.

Nothing is written to a register and no identifier is allocated. A person
resolves what is pending, and the custodian alone can accept a candidate.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from oc.core.canonical import digest_bytes, digest_object
from oc.core.contracts import SCHEMA_VERSION, parse_time
from oc.core.errors import OcError, Reason
from oc.core.interfaces import ReviewRegistry
from oc.core.schema import validate
from oc.recovery.reasons import RecoveryReason as R
from oc.recovery.register import (
    TABS,
    batch_key,
    check_batch,
    check_profile,
    contamination,
    identity_faults,
    is_confirmed,
    profile_digest,
)
from oc.recovery.rows import Row, near_key, read_row, read_table

DISPOSITIONS = ("candidate", "duplicate", "pending", "rejected")


@dataclass(frozen=True, slots=True)
class Known:
    """A candidate from an earlier dry run."""

    record_id: str
    raw_digest: str
    names: frozenset[str]
    url_key: str | None
    source_key: str | None
    claim_key: str | None


def report_digest(report: Mapping[str, Any]) -> str:
    return digest_object("recovery.report", dict(report))


def _known(reports: Iterable[Mapping[str, Any]], tab: str) -> list[Known]:
    found: dict[tuple[str, str], Known] = {}
    for report in reports:
        validate(report, "v1/recovery/report.schema.json")
        for row in report["rows"]:
            if row["tab"] == tab and row["disposition"] == "candidate":
                found[row["record_id"], row["raw_digest"]] = Known(
                    row["record_id"],
                    row["raw_digest"],
                    frozenset({row["record_id"], *row["aliases"]}),
                    row["url_key"],
                    row["source_key"],
                    row["claim_key"],
                )
    return [found[key] for key in sorted(found)]


def _as_known(row: Row) -> Known:
    names = frozenset({row.record_id, *row.aliases})
    return Known(row.record_id, row.raw_digest, names, row.url_key, row.source_key, row.claim_key)


def _match(rows: Sequence[Row], known: Sequence[Known]) -> None:
    """Compare each row with earlier candidates and with the rows above it."""
    earlier = list(known)
    by_id: dict[str, set[str]] = {}
    for item in (*known, *(_as_known(r) for r in rows if r.disposition != "rejected")):
        by_id.setdefault(item.record_id, set()).add(item.raw_digest)
    spellings: dict[str, set[str]] = {}
    for name in by_id:
        spellings.setdefault(near_key(name), set()).add(name)

    for row in rows:
        if row.disposition == "rejected" or not row.record_id.strip():
            continue
        if len(by_id[row.record_id]) > 1:
            # Every version waits: choosing the first or last would be a guess.
            row.hold(R.RECOVERY_ID_COLLISION)
        if len(spellings[near_key(row.record_id)]) > 1:
            row.hold(R.RECOVERY_ID_NEAR_MATCH)
        if any((k.record_id, k.raw_digest) == (row.record_id, row.raw_digest) for k in earlier):
            _duplicate(row, row.record_id)
            continue
        for item in earlier:
            _compare(row, item)
        earlier.append(_as_known(row))


def _duplicate(row: Row, record_id: str) -> None:
    row.related.add(("DUPLICATE_OF", record_id))
    if row.disposition == "candidate":
        row.disposition = "duplicate"
        row.codes.add(R.RECOVERY_ALREADY_KNOWN)


def _compare(row: Row, item: Known) -> None:
    if row.record_id == item.record_id:
        return  # another version under the same identifier: already held as a collision
    same_claim = row.claim_key is not None and row.claim_key == item.claim_key
    if item.names & {row.record_id, *row.aliases}:  # one of them lists the other as an alias
        if same_claim:
            _duplicate(row, item.record_id)
        else:
            row.hold(R.RECOVERY_ALIAS_CONFLICT)
        return
    if row.url_key is None or row.url_key != item.url_key:
        return
    if row.source_key is None or item.source_key is None:
        row.hold(R.RECOVERY_REVISION_UNKNOWN)
    elif row.source_key != item.source_key:
        row.related.add(("SAME_URL_OTHER_REVISION", item.record_id))
    elif same_claim:
        row.related.add(("POSSIBLE_DUPLICATE_OF", item.record_id))
        row.hold(R.RECOVERY_POSSIBLE_DUPLICATE)
    else:
        row.related.add(("SAME_SOURCE_OTHER_CLAIM", item.record_id))


def _links(rows: Sequence[Row], known: Sequence[Known]) -> None:
    """Follow corrections and supersessions, within a tab."""
    names = {name for item in known for name in item.names}
    here: dict[str, list[Row]] = {}
    for row in rows:
        if row.disposition != "rejected" and row.record_id.strip():
            for name in {row.record_id, *row.aliases}:
                here.setdefault(name, []).append(row)

    def targets(row: Row) -> list[str]:
        return [name for name in (row.corrects, row.supersedes) if name is not None]

    def reaches_itself(row: Row) -> bool:
        queue, seen = targets(row), set()
        own = {row.record_id, *row.aliases}
        while queue:
            name = queue.pop()
            if name in own:
                return True
            if name not in seen:
                seen.add(name)
                queue.extend(t for other in here.get(name, ()) for t in targets(other))
        return False

    for row in rows:
        if row.disposition == "rejected":
            continue
        if any(name not in here and name not in names for name in targets(row)):
            row.hold(R.RECOVERY_CORRECTION_BROKEN)
        if reaches_itself(row):
            row.hold(R.RECOVERY_CORRECTION_CYCLE)

    changed = True
    while changed:
        changed = False
        for row in rows:
            if row.disposition not in ("candidate", "duplicate"):
                continue
            if any(o.disposition == "pending" for n in targets(row) for o in here.get(n, ())):
                row.hold(R.RECOVERY_TARGET_PENDING)
                changed = True


def _join(
    resources: Sequence[Row],
    evidence: Sequence[Row],
    known_resources: Sequence[Known],
    known_evidence: Sequence[Known],
) -> None:
    """Check both directions between resources and their evidence."""
    evidence_ids = {item.record_id for item in known_evidence}
    evidence_ids |= {row.record_id for row in evidence if row.disposition != "rejected"}
    for row in resources:
        if row.disposition != "rejected" and set(row.evidence_ids) - evidence_ids:
            row.hold(R.RECOVERY_EVIDENCE_MISSING)

    usable = {name for item in known_resources for name in item.names}
    waiting: set[str] = set()
    for row in resources:
        if row.disposition in ("candidate", "duplicate"):
            usable |= {row.record_id, *row.aliases}
        elif row.disposition == "pending":
            waiting |= {row.record_id, *row.aliases}
    for row in evidence:
        if row.disposition == "rejected" or row.resource_id in usable - waiting:
            continue
        waits = row.resource_id is not None and row.resource_id in waiting
        row.hold(R.RECOVERY_TARGET_PENDING if waits else R.RECOVERY_EVIDENCE_ORPHAN)


def _read_tab(
    tab: str,
    profile: Mapping[str, Any] | None,
    data: bytes,
    refuse: Sequence[R],
    hold: Sequence[R],
) -> list[Row]:
    header, body = read_table(data)
    if profile is not None and header == profile[tab]["columns"] and not refuse:
        rows = [read_row(tab, number, cells, profile) for number, cells in body]
    else:
        # The columns have no known meaning here, so no cell is interpreted.
        rows = [
            Row(tab, number, digest_object("recovery.row", {"tab": tab, "cells": cells}))
            for number, cells in body
        ]
        for row in rows:
            row.hold(R.RECOVERY_PROFILE_MISSING if profile is None else R.RECOVERY_SCHEMA_MISMATCH)
    for row in rows:
        for code in hold:
            row.hold(code)
        if refuse:
            row.codes.clear()
            for code in refuse:
                row.reject(code)
    return rows


def _counts(rows: Sequence[Row] | None) -> dict[str, int] | None:
    if rows is None:
        return None
    found = Counter(row.disposition for row in rows)
    return {"received": len(rows)} | {name: found[name] for name in DISPOSITIONS}


def dry_run(
    batch: Any,
    tables: Mapping[str, bytes],
    profile: Any | None,
    reviews: ReviewRegistry | None,
    as_of: str,
    previous: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """The private reconciliation report for one export.

    `tables` holds the exported CSV of each tab. `previous` holds earlier
    reports, whose candidates are not proposed again.
    """
    parse_time(as_of)
    batch = check_batch(batch)
    profile = check_profile(profile) if profile is not None else None
    refuse = contamination(profile, batch)
    faults = set(refuse)
    if profile is None:
        faults.add(R.RECOVERY_PROFILE_MISSING)
    else:
        faults |= set(identity_faults(profile, batch))
        if not is_confirmed(profile, reviews, as_of):
            faults.add(R.RECOVERY_REGISTER_UNCONFIRMED)

    # An export that differs from the description may be a different register
    # with the same layout, so none of its rows can be a candidate yet.
    hold = sorted(faults - {R.RECOVERY_REGISTER_UNCONFIRMED, R.RECOVERY_PROFILE_MISSING})
    rows: dict[str, list[Row] | None] = {}
    for tab in TABS:
        if batch[tab] is None:
            rows[tab] = None
            continue
        data = tables[tab]
        if digest_bytes(data) != batch[tab]["digest"]:
            raise OcError(Reason.DIGEST_MISMATCH, "a sheet differs from the manifest", where=tab)
        rows[tab] = _read_tab(tab, profile, data, refuse, hold)
        header, _ = read_table(data)
        if profile is not None and header != profile[tab]["columns"]:
            faults.add(R.RECOVERY_SCHEMA_MISMATCH)

    known = {tab: _known(previous, tab) for tab in TABS}
    for tab in TABS:
        _match(rows[tab] or (), known[tab])
        _links(rows[tab] or (), known[tab])
    _join(rows["resources"] or (), rows["evidence"] or (), known["resources"], known["evidence"])
    _links(rows["resources"] or (), known["resources"])  # a join can make a target pending

    report = {
        "schema_version": SCHEMA_VERSION,
        "project": batch["project"],
        "batch_key": batch_key(batch),
        "profile_digest": profile_digest(profile) if profile is not None else None,
        "as_of": as_of,
        "status": "REJECTED" if refuse else "PENDING_REGISTER_LOOKUP" if faults else "DRY_RUN",
        "register_codes": sorted(code.value for code in faults),
        "source": {
            "register_id": batch["register_id"],
            "register_version": batch["register_version"],
            "file_revision": batch["file"]["revision"],
            "file_digest": batch["file"]["digest"],
            "exported_at": batch["exported_at"],
        },
        "resources": _counts(rows["resources"]),
        "evidence": _counts(rows["evidence"]),
        "accepted": None,
        "last_readback": None,
        "rows": [row.to_dict() for tab in TABS for row in rows[tab] or ()],
    }
    check_report(report)
    return report


def check_report(report: Mapping[str, Any]) -> None:
    """The counts must account for every row exactly once."""
    validate(report, "v1/recovery/report.schema.json")
    for tab in TABS:
        rows = [row["disposition"] for row in report["rows"] if row["tab"] == tab]
        counts = report[tab]
        expected = {"received": len(rows)} | {name: rows.count(name) for name in DISPOSITIONS}
        if counts is None and not rows:
            continue
        if counts != expected or counts["received"] != sum(counts[n] for n in DISPOSITIONS):
            raise OcError(R.RECOVERY_STATE_DAMAGED, "the counts do not match the rows", where=tab)


def receipt(report: Mapping[str, Any]) -> dict[str, Any]:
    """The part of a report that names no record, file or person."""
    codes = Counter(code for row in report["rows"] for code in row["reason_codes"])
    shared = (
        "schema_version", "batch_key", "profile_digest", "as_of", "status", "register_codes",
        "resources", "evidence", "accepted", "last_readback",
    )  # fmt: skip
    found = {key: report[key] for key in shared} | {
        "report_digest": report_digest(report),
        "reason_counts": [{"reason_code": c, "rows": codes[c]} for c in sorted(codes)],
        "written": False,
    }
    validate(found, "v1/recovery/receipt.schema.json")
    return found
