"""Read-only Google Drive staging boundary. Connectors are supplied by the caller."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from oc.core.canonical import digest_bytes, digest_object
from oc.core.contracts import SCHEMA_VERSION, parse_time
from oc.core.errors import OcError, Reason
from oc.core.interfaces import ReviewRegistry
from oc.core.paths import MAX_SOURCE_BYTES
from oc.recovery.reasons import RecoveryReason as R
from oc.recovery.reconcile import verify_sheets
from oc.recovery.register import TABS, check_batch, check_profile, identity_faults, is_confirmed


@dataclass(frozen=True, slots=True)
class DriveSheet:
    sheet_id: str
    title: str
    csv: bytes


@dataclass(frozen=True, slots=True)
class DriveSnapshot:
    """One exact Google spreadsheet revision and its two exported tabs."""

    file_id: str
    file_name: str
    revision: str
    project: str
    custodian_ref: str
    register_version: str
    exported_at: str
    resources: DriveSheet | None
    evidence: DriveSheet | None


class DriveReader(Protocol):
    """Fetch a single pinned, authorized export. No listing or write interface."""

    def export_revision(self, file_id: str, revision: str) -> DriveSnapshot | None: ...


@dataclass(frozen=True, slots=True)
class DriveRevision:
    file_id: str
    revision: str
    exported_at: str
    capture_digest: str


class DriveVersionReader(DriveReader, Protocol):
    """List pinned captures for this workbook only, without returning sheet bytes."""

    def captured_revisions(self, file_id: str) -> Sequence[DriveRevision]: ...


@dataclass(frozen=True, slots=True)
class StagedExport:
    batch: dict[str, Any]
    tables: dict[str, bytes]
    capture_digest: str


def _confirmed(profile: Any, reviews: ReviewRegistry | None, as_of: str) -> dict[str, Any]:
    checked = check_profile(profile)
    parse_time(as_of)
    if not is_confirmed(checked, reviews, as_of):
        raise OcError(
            R.RECOVERY_REGISTER_UNCONFIRMED, "the custodian has not confirmed the profile"
        )
    if any(not checked[tab].get("sheet_id") for tab in TABS):
        raise OcError(R.RECOVERY_SHEET_ID_UNVERIFIED, "the profile must pin both Drive tab IDs")
    return checked


def captured_revisions(
    connector: DriveVersionReader,
    profile: Any,
    reviews: ReviewRegistry | None,
    as_of: str,
) -> tuple[DriveRevision, ...]:
    """Validate the finite revision inventory of the confirmed workbook."""
    checked = _confirmed(profile, reviews, as_of)
    latest = parse_time(as_of)
    received = connector.captured_revisions(checked["register_id"])
    if len(received) > 4096:
        raise OcError(Reason.SOURCE_TOO_LARGE, "the revision inventory exceeds its limit")
    items = {}
    for item in received:
        if item.file_id != checked["register_id"]:
            raise OcError(R.RECOVERY_REGISTER_MISMATCH, "inventory contains another workbook")
        if not item.revision.strip() or item.revision in items:
            raise OcError(
                R.RECOVERY_REVISION_CONFLICT, "inventory contains ambiguous revision identities"
            )
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", item.capture_digest):
            raise OcError(R.RECOVERY_SOURCE_DIGEST_INVALID, "inventory capture digest is invalid")
        if parse_time(item.exported_at) > latest:
            raise OcError(R.RECOVERY_EXPORT_IN_FUTURE, "inventory contains a future capture")
        items[item.revision] = item
    return tuple(sorted(items.values(), key=lambda item: (item.exported_at, item.revision)))


def stage_drive(
    connector: DriveReader,
    profile: Any,
    reviews: ReviewRegistry | None,
    as_of: str,
    revision: str,
    *,
    expected: DriveRevision | None = None,
) -> StagedExport:
    """Check custody before reading and return verified bytes for the local dry run."""
    checked = _confirmed(profile, reviews, as_of)
    if not revision.strip():
        raise OcError(R.RECOVERY_VERSION_MISMATCH, "an exact Drive file revision is required")
    if expected is not None and (
        expected.file_id != checked["register_id"] or expected.revision != revision
    ):
        raise OcError(
            R.RECOVERY_VERSION_MISMATCH, "the capture pin names a different file revision"
        )
    snapshot = connector.export_revision(checked["register_id"], revision)
    if snapshot is None:
        raise OcError(Reason.SOURCE_MISSING, "the requested Drive revision is unavailable")
    if snapshot.revision != revision:
        raise OcError(R.RECOVERY_VERSION_MISMATCH, "Drive returned a different file revision")

    tabs = {"resources": snapshot.resources, "evidence": snapshot.evidence}
    tables = {}
    sheets: dict[str, dict[str, str] | None] = {}
    for tab, sheet in tabs.items():
        sheets[tab] = None
        if sheet is not None:
            if len(sheet.csv) > MAX_SOURCE_BYTES:
                raise OcError(
                    Reason.SOURCE_TOO_LARGE, "the staged sheet exceeds the size limit", where=tab
                )
            tables[tab] = sheet.csv
            sheets[tab] = {
                "sheet_id": sheet.sheet_id,
                "title": sheet.title,
                "path": f"{tab}.csv",
                "digest": digest_bytes(sheet.csv),
            }

    batch = check_batch(
        {
            "schema_version": SCHEMA_VERSION,
            "project": snapshot.project,
            "custodian_ref": snapshot.custodian_ref,
            "register_id": snapshot.file_id,
            "register_version": snapshot.register_version,
            "exported_at": snapshot.exported_at,
            "file": {
                "name": snapshot.file_name,
                "revision": snapshot.revision,
                "digest": digest_object("recovery.drive_export", sheets),
            },
            **sheets,
        }
    )
    faults = identity_faults(checked, batch, as_of) or verify_sheets(batch, tables, checked)
    if faults:
        raise OcError(faults[0], "the staged export does not match the confirmed register")
    capture_digest = digest_object(
        "recovery.drive_capture",
        {
            "file_id": snapshot.file_id,
            "revision": snapshot.revision,
            "project": snapshot.project,
            "custodian": snapshot.custodian_ref,
            "version": snapshot.register_version,
            "sheets": sheets,
        },
    )
    if expected is not None and (
        expected.capture_digest != capture_digest or expected.exported_at != batch["exported_at"]
    ):
        raise OcError(R.RECOVERY_REVISION_CONFLICT, "the staged bytes differ from the capture pin")
    return StagedExport(batch, tables, capture_digest)
