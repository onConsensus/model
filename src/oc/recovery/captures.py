"""Read-only connector for custody-approved, retained Drive revision captures."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from oc.core.canonical import loads
from oc.core.contracts import check_version
from oc.core.errors import OcError, Reason
from oc.core.interfaces import ReviewRegistry
from oc.core.paths import read_verified, safe_relpath
from oc.core.schema import validate
from oc.recovery.drive import (
    DriveRevision,
    DriveSheet,
    DriveSnapshot,
    StagedExport,
    _confirmed,
    captured_revisions,
    stage_drive,
)
from oc.recovery.reasons import RecoveryReason as R
from oc.recovery.register import check_batch, identity_faults


@dataclass(frozen=True, slots=True)
class _Capture:
    revision: DriveRevision
    batch_path: str
    batch_digest: str


class _RetainedExports:
    def __init__(
        self,
        root: Path,
        inventory_digest: str,
        profile: dict[str, Any],
        as_of: str,
    ) -> None:
        inventory = loads(read_verified(root, "inventory.json", inventory_digest))
        check_version(inventory)
        validate(inventory, "v1/recovery/capture_inventory.schema.json")
        self._file = inventory["file_id"]
        if self._file != profile["register_id"]:
            raise OcError(R.RECOVERY_REGISTER_MISMATCH, "capture inventory names another register")
        self._captures: dict[str, _Capture] = {}
        self._root = root
        self._profile = profile
        self._as_of = as_of
        for row in inventory["captures"]:
            revision = row["revision"]
            if revision in self._captures:
                raise OcError(R.RECOVERY_REVISION_CONFLICT, "a capture revision was listed twice")
            safe_relpath(row["batch_path"])
            self._captures[revision] = _Capture(
                DriveRevision(self._file, revision, row["exported_at"], row["capture_digest"]),
                row["batch_path"],
                row["batch_digest"],
            )

    def captured_revisions(self, file_id: str) -> tuple[DriveRevision, ...]:
        if file_id != self._file:
            return ()
        return tuple(row.revision for row in self._captures.values())

    def export_revision(self, file_id: str, revision: str) -> DriveSnapshot | None:
        if file_id != self._file or revision not in self._captures:
            return None
        capture = self._captures[revision]
        batch = check_batch(
            loads(read_verified(self._root, capture.batch_path, capture.batch_digest))
        )
        if (
            batch["file"]["revision"] != revision
            or batch["exported_at"] != capture.revision.exported_at
        ):
            raise OcError(
                R.RECOVERY_REVISION_CONFLICT, "batch metadata differs from the capture pin"
            )
        if faults := identity_faults(self._profile, batch, self._as_of):
            raise OcError(faults[0], "capture metadata differs from the confirmed register")
        parent = safe_relpath(capture.batch_path).parent

        def read_sheet(tab: str) -> DriveSheet | None:
            sheet = batch[tab]
            if sheet is None:
                return None
            if not sheet.get("sheet_id"):
                raise OcError(R.RECOVERY_SHEET_ID_UNVERIFIED, "captured tab has no stable ID")
            path = parent / safe_relpath(sheet["path"])
            return DriveSheet(
                sheet["sheet_id"],
                sheet["title"],
                read_verified(self._root, path.as_posix(), sheet["digest"]),
            )

        return DriveSnapshot(
            file_id,
            batch["file"]["name"],
            revision,
            batch["project"],
            batch["custodian_ref"],
            batch["register_version"],
            batch["exported_at"],
            read_sheet("resources"),
            read_sheet("evidence"),
        )


def stage_retained(
    root: Path,
    inventory_digest: str,
    profile: Any,
    reviews: ReviewRegistry | None,
    as_of: str,
    revision: str,
) -> StagedExport:
    """Bind the recovered bytes to the confirmed register and explicit revision."""
    checked = _confirmed(profile, reviews, as_of)
    reader = _RetainedExports(root, inventory_digest, checked, as_of)
    inventory = captured_revisions(reader, checked, reviews, as_of)
    match = next((pin for pin in inventory if pin.revision == revision), None)
    if match is None:
        raise OcError(Reason.SOURCE_MISSING, "the requested capture is not present")
    return stage_drive(reader, checked, reviews, as_of, revision, expected=match)
