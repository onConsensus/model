"""Sort every row of an export into candidate, duplicate, pending or rejected.

Nothing is written to a register and no identifier is allocated. A person
resolves what is pending, and the custodian alone can accept a candidate.
"""

from __future__ import annotations

import datetime as dt
from collections import Counter, defaultdict, deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import chain
from typing import Any

from oc.core.canonical import digest_bytes, digest_object
from oc.core.contracts import SCHEMA_VERSION, parse_time
from oc.core.errors import OcError, Reason
from oc.core.interfaces import ReviewRegistry
from oc.core.paths import MAX_SOURCE_BYTES
from oc.core.schema import validate
from oc.recovery.assessment import assess_row, sync_plan
from oc.recovery.matching import TitleLookup, similar, title_terms
from oc.recovery.migration import profile_delta
from oc.recovery.reasons import RecoveryReason as R
from oc.recovery.records import readiness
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
IDENTITY_CODES = frozenset(
    {
        R.RECOVERY_ID_COLLISION,
        R.RECOVERY_ID_NEAR_MATCH,
        R.RECOVERY_ALIAS_CONFLICT,
        R.RECOVERY_METADATA_NEAR_MATCH,
        R.RECOVERY_RESULT_CONFLICT,
    }
)


@dataclass(frozen=True, slots=True)
class Known:
    """A candidate from an earlier dry run."""

    record_id: str
    raw_digest: str
    names: frozenset[str]
    url_key: str | None
    source_key: str | None
    claim_key: str | None
    resource_id: str | None
    title: str
    outcome: tuple[str, str | None, str | None, str | None] | None
    mapped_digest: str | None
    targets: tuple[str, ...]
    identity_codes: frozenset[R] = frozenset()


def report_digest(report: Mapping[str, Any]) -> str:
    return digest_object("recovery.report", dict(report))


def _eligible(
    reports: Iterable[Mapping[str, Any]],
    profiles: Sequence[Mapping[str, Any]],
    as_of: str,
) -> list[Mapping[str, Any]]:
    by_digest = {profile_digest(profile): profile for profile in profiles}
    eligible = []
    for report in reports:
        check_report(report)
        profile = by_digest.get(report["profile_digest"])
        source = report["source"]
        if (
            profile is not None
            and report["status"] == "DRY_RUN"
            and report["project"] == profile["project"]
            and parse_time(source["exported_at"])
            <= parse_time(report["as_of"])
            <= parse_time(as_of)
            and all(
                source.get(key) == profile[key]
                for key in ("register_id", "register_version", "custodian_ref")
            )
            and all(
                (sheet := source.get("sheets", {}).get(tab)) is not None
                and sheet["id"] == profile[tab].get("sheet_id")
                and sheet["header_digest"]
                == digest_object("recovery.header", profile[tab]["columns"])
                for tab in TABS
            )
        ):
            eligible.append(report)
    return sorted(
        eligible, key=lambda report: (report["source"]["exported_at"], report_digest(report))
    )


def _snapshot_faults(batch: Mapping[str, Any], history: Sequence[Mapping[str, Any]]) -> set[R]:
    file = batch["file"]
    observed = parse_time(batch["exported_at"])
    found = set()
    for report in history:
        source = report["source"]
        if source["file_revision"] == file["revision"] and (
            source["file_digest"] != file["digest"]
            or any(
                (batch[tab] or {}).get("digest") != source["sheets"][tab]["digest"] for tab in TABS
            )
        ):
            found.add(R.RECOVERY_REVISION_CONFLICT)
        earlier = parse_time(source["exported_at"])
        if observed < earlier:
            found.add(R.RECOVERY_EXPORT_STALE)
        elif observed == earlier and source["file_revision"] != file["revision"]:
            found.add(R.RECOVERY_EXPORT_ORDER_UNKNOWN)
    return found


def _history(reports: Iterable[Mapping[str, Any]]) -> dict[str, list[Known]]:
    found: dict[str, dict[tuple[str, str], Known]] = {tab: {} for tab in TABS}
    for report in reports:
        for row in report["rows"]:
            codes = frozenset(code for code in IDENTITY_CODES if code in row["reason_codes"])
            if row["disposition"] != "candidate" and not codes:
                continue
            tab = found[row["tab"]]
            key = row["record_id"], row["raw_digest"]
            if key in tab:
                codes |= tab[key].identity_codes
            metadata = _metadata(row)
            tab[key] = Known(
                row["record_id"],
                row["raw_digest"],
                frozenset({row["record_id"], *row["aliases"]}),
                row["url_key"],
                row["source_key"],
                row["claim_key"],
                row["resource_id"],
                metadata.get("title", ""),
                _outcome(row, metadata),
                row.get("mapped_digest"),
                tuple(name for name in (row["corrects"], row["supersedes"]) if name is not None),
                codes,
            )
    return {name: [tab[key] for key in sorted(tab)] for name, tab in found.items()}


def _as_known(row: Row) -> Known:
    names = frozenset({row.record_id, *row.aliases})
    metadata: Mapping[str, Any] = row.resource or row.study or row.evidence or {}
    return Known(
        row.record_id,
        row.raw_digest,
        names,
        row.url_key,
        row.source_key,
        row.claim_key,
        row.resource_id,
        metadata.get("title", ""),
        (metadata["result"], row.destination, row.corrects, row.supersedes) if metadata else None,
        row.mapped_digest,
        _targets(row),
    )


def _metadata(row: Mapping[str, Any]) -> Mapping[str, Any]:
    record: Mapping[str, Any] = (
        row.get("historical_study")
        or row.get("research_resource")
        or row.get("scientific_evidence")
        or {}
    )
    return record


def _outcome(
    row: Mapping[str, Any], meta: Mapping[str, Any]
) -> tuple[str, str | None, str | None, str | None] | None:
    if not meta:
        return None
    return str(meta["result"]), row["destination"], row["corrects"], row["supersedes"]


def _match(rows: Sequence[Row], known: Sequence[Known], *, migrated: bool = False) -> None:
    """Compare exact IDs, aliases and source locations with relevant earlier rows."""
    earlier: list[tuple[Known, Row | None]] = []
    indexed: dict[str, set[int]] = defaultdict(set)
    locations: dict[str, set[int]] = defaultdict(set)
    by_id: dict[str, set[str]] = defaultdict(set)
    spellings: dict[str, set[str]] = defaultdict(set)
    titles = TitleLookup()
    title_index: list[frozenset[str]] = []

    def content(raw: str, mapped: str | None) -> str:
        return mapped if migrated and mapped is not None else raw

    def index(item: Known, row: Row | None) -> None:
        position = len(earlier)
        earlier.append((item, row))
        words = title_terms(item.title)
        title_index.append(words)
        titles.add(position, words)
        for name in item.names:
            indexed[name].add(position)
        if item.url_key is not None:
            locations[item.url_key].add(position)

    for item in known:
        index(item, None)
    for record_id, raw_digest in chain(
        ((item.record_id, content(item.raw_digest, item.mapped_digest)) for item in known),
        (
            (r.record_id, content(r.raw_digest, r.mapped_digest))
            for r in rows
            if r.disposition != "rejected"
        ),
    ):
        by_id[record_id].add(raw_digest)
        spellings[near_key(record_id)].add(record_id)

    for row in rows:
        if row.disposition == "rejected" or not row.record_id.strip():
            continue
        if len(by_id[row.record_id]) > 1:
            row.hold(R.RECOVERY_ID_COLLISION)
        if len(spellings[near_key(row.record_id)]) > 1:
            row.hold(R.RECOVERY_ID_NEAR_MATCH)
        item = _as_known(row)
        names = {position for name in item.names for position in indexed[name]}
        related = names | (locations[row.url_key] if row.url_key is not None else set())
        exact = False
        for position in sorted(related):
            other, earlier_row = earlier[position]
            if position in names:
                for code in other.identity_codes:
                    row.hold(code)
            if other.record_id == row.record_id and content(
                other.raw_digest, other.mapped_digest
            ) == content(row.raw_digest, row.mapped_digest):
                exact = True
                _duplicate(row, row.record_id)
            elif other.record_id != row.record_id:
                _compare(row, item, other, earlier_row)
        if not exact:
            words = title_terms(item.title)
            for position in sorted(titles.candidates(words) - related):
                other, peer = earlier[position]
                if other.record_id != row.record_id and similar(words, title_index[position]):
                    row.related.add(("POSSIBLE_DUPLICATE_OF", other.record_id))
                    row.hold(R.RECOVERY_METADATA_NEAR_MATCH)
                    if peer is not None:
                        peer.hold(R.RECOVERY_METADATA_NEAR_MATCH)
                    if sum(link[0] == "POSSIBLE_DUPLICATE_OF" for link in row.related) >= 3:
                        break
            index(item, row)


def _duplicate(row: Row, record_id: str) -> None:
    row.related.add(("DUPLICATE_OF", record_id))
    if row.disposition == "candidate":
        row.disposition = "duplicate"
        row.codes.add(R.RECOVERY_ALREADY_KNOWN)


def _compare(row: Row, current: Known, item: Known, earlier_row: Row | None) -> None:
    same_claim = row.claim_key is not None and row.claim_key == item.claim_key
    if item.names & current.names:
        explicit = item.record_id in current.names or row.record_id in item.names
        if explicit and same_claim and item.outcome is not None and item.outcome == current.outcome:
            _duplicate(row, item.record_id)
        else:
            row.hold(R.RECOVERY_ALIAS_CONFLICT)
            if earlier_row is not None:
                earlier_row.hold(R.RECOVERY_ALIAS_CONFLICT)
        return
    if row.url_key is None or row.url_key != item.url_key:
        return
    if row.source_key is None or item.source_key is None:
        row.hold(R.RECOVERY_REVISION_UNKNOWN)
    elif row.source_key != item.source_key:
        row.related.add(("SAME_URL_OTHER_REVISION", item.record_id))
    elif same_claim:
        row.related.add(("POSSIBLE_DUPLICATE_OF", item.record_id))
        if item.outcome and current.outcome and item.outcome[0] != current.outcome[0]:
            row.hold(R.RECOVERY_RESULT_CONFLICT)
            if earlier_row is not None:
                earlier_row.hold(R.RECOVERY_RESULT_CONFLICT)
        else:
            row.hold(R.RECOVERY_POSSIBLE_DUPLICATE)
    else:
        row.related.add(("SAME_SOURCE_OTHER_CLAIM", item.record_id))


def _names(rows: Sequence[Row]) -> dict[str, list[Row]]:
    found: dict[str, list[Row]] = defaultdict(list)
    for row in rows:
        if row.disposition != "rejected" and row.record_id.strip():
            for name in {row.record_id, *row.aliases}:
                found[name].append(row)
    return found


def _known_names(known: Sequence[Known]) -> dict[str, list[Known]]:
    found: dict[str, list[Known]] = defaultdict(list)
    for item in known:
        for name in item.names:
            found[name].append(item)
    return found


def _targets(row: Row) -> tuple[str, ...]:
    return tuple(name for name in (row.corrects, row.supersedes) if name is not None)


def _links(
    rows: Sequence[Row],
    here: Mapping[str, list[Row]],
    known: Mapping[str, list[Known]],
    dependents: dict[int, list[Row]],
) -> None:
    """Check correction links and record which pending rows can block others."""
    for row in rows:
        if row.disposition == "rejected":
            continue
        targets = _targets(row)
        if any(name not in here and name not in known for name in targets):
            row.hold(R.RECOVERY_CORRECTION_BROKEN)
        if any(item.identity_codes for name in targets for item in known.get(name, ())):
            row.hold(R.RECOVERY_TARGET_PENDING)
        duplicates = (name for relation, name in row.related if relation == "DUPLICATE_OF")
        for name in chain(targets, duplicates):
            for target in here.get(name, ()):
                if target is not row:
                    dependents[id(target)].append(row)
        queue, seen = list(targets), set()
        own = {row.record_id, *row.aliases}
        while queue:
            name = queue.pop()
            if name in own:
                row.hold(R.RECOVERY_CORRECTION_CYCLE)
                break
            if name not in seen:
                seen.add(name)
                queue.extend(t for other in here.get(name, ()) for t in _targets(other))
                queue.extend(t for other in known.get(name, ()) for t in other.targets)


def _join(rows: Mapping[str, list[Row] | None], known: Mapping[str, list[Known]]) -> None:
    """Check ownership and propagate quarantine through evidence and corrections."""
    resources, evidence = rows["resources"] or [], rows["evidence"] or []
    owners, evidence_names = _names(resources), _names(evidence)
    past_owners = _known_names(known["resources"])
    past_evidence = _known_names(known["evidence"])
    dependents: dict[int, list[Row]] = defaultdict(list)

    for row in evidence:
        if row.disposition == "rejected":
            continue
        owner = row.resource_id or ""
        current, previous = owners.get(owner, ()), past_owners.get(owner, ())
        if not current and not previous:
            row.hold(R.RECOVERY_EVIDENCE_ORPHAN)
        if any(item.identity_codes for item in previous):
            row.hold(R.RECOVERY_TARGET_PENDING)
        for target in current:
            dependents[id(target)].append(row)

    for row in resources:
        if row.disposition == "rejected":
            continue
        owner_names = {row.record_id, *row.aliases}
        owner_names.update(name for relation, name in row.related if relation == "DUPLICATE_OF")
        for evidence_id in row.evidence_ids:
            current = evidence_names.get(evidence_id, ())
            previous = past_evidence.get(evidence_id, ())
            if not current and not previous:
                row.hold(R.RECOVERY_EVIDENCE_MISSING)
            for item in (*current, *previous):
                owner = item.resource_id or ""
                known_owners = {r.record_id for r in owners.get(owner, ())}
                known_owners.update(r.record_id for r in past_owners.get(owner, ()))
                if not owner_names.intersection({owner, *known_owners}):
                    row.hold(R.RECOVERY_EVIDENCE_OWNER_MISMATCH)
                if isinstance(item, Row):
                    dependents[id(item)].append(row)
                elif item.identity_codes:
                    row.hold(R.RECOVERY_TARGET_PENDING)

    _links(resources, owners, past_owners, dependents)
    _links(evidence, evidence_names, past_evidence, dependents)
    pending = deque(row for row in (*resources, *evidence) if row.disposition == "pending")
    while pending:
        for row in dependents[id(pending.popleft())]:
            if row.disposition in ("candidate", "duplicate"):
                row.hold(R.RECOVERY_TARGET_PENDING)
                pending.append(row)


def _read_tab(
    tab: str,
    body: Sequence[tuple[int, list[str]]],
    profile: Mapping[str, Any] | None,
    refuse: Sequence[R],
    hold: Sequence[R],
    exported_at: dt.datetime,
) -> list[Row]:
    if profile is not None and not hold:
        return [read_row(tab, number, cells, profile, exported_at) for number, cells in body]

    # Identity or headers are unresolved. Keep only the row location and digest.
    rows = [
        Row(tab, number, digest_object("recovery.row", {"tab": tab, "cells": cells}))
        for number, cells in body
    ]
    for row in rows:
        for code in refuse or hold:
            if refuse:
                row.reject(code)
            else:
                row.hold(code)
    return rows


def _tables(
    batch: Mapping[str, Any],
    tables: Mapping[str, bytes],
) -> dict[str, tuple[list[str], list[tuple[int, list[str]]]]]:
    parsed = {}
    for tab in TABS:
        if batch[tab] is None:
            continue
        if tab not in tables:
            raise OcError(Reason.SOURCE_MISSING, "missing sheet declared in manifest", where=tab)
        data = tables[tab]
        if len(data) > MAX_SOURCE_BYTES:
            raise OcError(Reason.SOURCE_TOO_LARGE, "the sheet exceeds the size limit", where=tab)
        if digest_bytes(data) != batch[tab]["digest"]:
            raise OcError(Reason.DIGEST_MISMATCH, "a sheet differs from the manifest", where=tab)
        parsed[tab] = read_table(data)
    return parsed


def _header_faults(
    profile: Mapping[str, Any] | None,
    headers: Mapping[str, list[str]],
) -> tuple[R, ...]:
    if profile is not None and any(
        header != profile[tab]["columns"] for tab, header in headers.items()
    ):
        return (R.RECOVERY_SCHEMA_MISMATCH,)
    return ()


def verify_sheets(
    batch: Mapping[str, Any],
    tables: Mapping[str, bytes],
    profile: Mapping[str, Any] | None,
) -> tuple[R, ...]:
    """The CLI can check actual sheet digests and header order during discovery."""
    return _header_faults(profile, {tab: pair[0] for tab, pair in _tables(batch, tables).items()})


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
    *,
    previous_profile: Mapping[str, Any] | None = None,
    include_plan: bool = False,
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
    migration = None
    history: list[Mapping[str, Any]] = []
    if profile is None:
        faults.add(R.RECOVERY_PROFILE_MISSING)
    else:
        faults.update(identity_faults(profile, batch, as_of))
        if not is_confirmed(profile, reviews, as_of):
            faults.add(R.RECOVERY_REGISTER_UNCONFIRMED)
        profiles = [profile]
        if previous_profile is not None:
            migration = profile_delta(previous_profile, profile)
            if migration["status"] == "MAPPABLE" and is_confirmed(previous_profile, reviews, as_of):
                profiles.append(dict(previous_profile))
            else:
                faults.add(R.RECOVERY_MIGRATION_UNVERIFIED)
        if not faults:
            history = _eligible(previous, profiles, as_of)
            faults.update(_snapshot_faults(batch, history))

    parsed = _tables(batch, tables)
    faults.update(_header_faults(profile, {tab: pair[0] for tab, pair in parsed.items()}))
    exported_at = parse_time(batch["exported_at"])
    holds = sorted(faults)
    rows = {
        tab: _read_tab(tab, parsed[tab][1], profile, refuse, holds, exported_at)
        if tab in parsed
        else None
        for tab in TABS
    }
    described = profile_digest(profile) if profile is not None else None
    if not faults:
        known = _history(history)
        for tab in TABS:
            _match(rows[tab] or (), known[tab], migrated=migration is not None)
        _join(rows, known)

    report = {
        "schema_version": SCHEMA_VERSION,
        "project": batch["project"],
        "batch_key": batch_key(batch),
        "profile_digest": described,
        "as_of": as_of,
        "status": "REJECTED" if refuse else "PENDING_REGISTER_LOOKUP" if faults else "DRY_RUN",
        "register_codes": sorted(code.value for code in faults),
        "source": {
            "register_id": batch["register_id"],
            "register_version": batch["register_version"],
            "file_revision": batch["file"]["revision"],
            "file_name": batch["file"]["name"],
            "custodian_ref": batch["custodian_ref"],
            "sheets": {
                tab: {
                    "id": batch[tab].get("sheet_id"),
                    "digest": batch[tab]["digest"],
                    "header_digest": digest_object("recovery.header", parsed[tab][0]),
                }
                if tab in parsed
                else None
                for tab in TABS
            },
            "file_digest": batch["file"]["digest"],
            "exported_at": batch["exported_at"],
        },
        "resources": _counts(rows["resources"]),
        "evidence": _counts(rows["evidence"]),
        "accepted": None,
        "last_readback": None,
        "rows": [
            row.to_dict() | {"readiness": readiness(not faults, row.disposition)}
            for tab in TABS
            for row in rows[tab] or ()
        ],
    }
    for row in report["rows"]:
        row["assessment"] = assess_row(row)
        links = [
            {"relation": key, "tab": row["tab"], "record_id": row[key]}
            for key in ("corrects", "supersedes")
            if row[key] is not None
        ]
        links.extend(
            {"relation": "cites_evidence", "tab": "evidence", "record_id": name}
            for name in row["evidence_ids"]
            if row["tab"] == "resources"
        )
        if row["resource_id"]:
            links.append(
                {"relation": "evidence_for", "tab": "resources", "record_id": row["resource_id"]}
            )
        if links:
            row["relationships"] = links
    if migration is not None:
        report["migration"] = migration
    if include_plan:
        report["sync_plan"] = sync_plan(report, history, migrated=migration is not None)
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
        if report["status"] != "DRY_RUN" and (counts["candidate"] or counts["duplicate"]):
            raise OcError(
                R.RECOVERY_STATE_DAMAGED, "an unconfirmed report contains proposed rows", where=tab
            )
    source = report["source"]
    sheets = source.get("sheets")
    if sheets is not None:
        key = batch_key(
            {
                "project": report["project"],
                "register_id": source["register_id"],
                "file": {"revision": source["file_revision"]},
                **sheets,
            }
        )
        if key != report["batch_key"]:
            raise OcError(R.RECOVERY_STATE_DAMAGED, "the report does not match its batch identity")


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
