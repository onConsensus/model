"""Is this export the authoritative register?

A profile describes the register: project, custodian, identity, version and
exact headers. It is only a description until the custodian confirms it, and
nothing here finds, guesses or creates a register.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import PROJECTS, check_version, parse_time
from oc.core.errors import OcError, Reason
from oc.core.interfaces import ReviewRegistry
from oc.core.schema import validate
from oc.recovery.reasons import RecoveryReason as R

TABS = ("resources", "evidence")


def profile_digest(profile: Mapping[str, Any]) -> str:
    """The digest a `register_confirmation` receipt has to name."""
    return digest_object("recovery.profile", dict(profile))


def check_profile(profile: Any) -> dict[str, Any]:
    check_version(profile)
    validate(profile, "v1/recovery/profile.schema.json")
    if profile["project"] not in PROJECTS:
        raise OcError(Reason.PROJECT_MISMATCH, "the profile belongs to another project")
    for tab in TABS:
        used = [column for column in profile[tab]["roles"].values() if column is not None]
        if len(set(used)) != len(used) or set(used) - set(profile[tab]["columns"]):
            raise OcError(R.RECOVERY_PROFILE_INVALID, "a role names no column, or a shared one")
    values = [item["value"].strip().casefold() for item in profile["kinds"]]
    if len(set(values)) != len(values):
        raise OcError(R.RECOVERY_PROFILE_INVALID, "a kind has two destinations")
    sheet_ids = [profile[tab].get("sheet_id") for tab in TABS]
    if sheet_ids[0] is not None and sheet_ids[0] == sheet_ids[1]:
        raise OcError(R.RECOVERY_PROFILE_INVALID, "two roles name the same tab")
    if profile["register_id"] in profile["excluded_registers"]:
        raise OcError(R.RECOVERY_PROFILE_INVALID, "the register is also excluded")
    return dict(profile)


def check_batch(batch: Any) -> dict[str, Any]:
    check_version(batch)
    validate(batch, "v1/recovery/batch.schema.json")
    parse_time(batch["exported_at"], "/exported_at")
    return dict(batch)


def batch_key(batch: Mapping[str, Any]) -> str:
    """The same project, file revision and content always give the same key."""
    payload = {tab: batch[tab] and batch[tab]["digest"] for tab in TABS}
    return digest_object(
        "recovery.batch",
        {
            "project": batch["project"],
            "register_id": batch["register_id"],
            "file_revision": batch["file"]["revision"],
            "payload_digest": digest_object("recovery.payload", payload),
        },
    )


def contamination(profile: Mapping[str, Any] | None, batch: Mapping[str, Any]) -> tuple[R, ...]:
    """Reasons to refuse the whole export as another project's."""
    found = set()
    if batch["project"] not in PROJECTS:
        found.add(R.RECOVERY_CROSS_PROJECT)
    if profile is not None:
        if batch["project"] != profile["project"]:
            found.add(R.RECOVERY_CROSS_PROJECT)
        if batch["register_id"] in profile["excluded_registers"]:
            found.add(R.RECOVERY_REGISTER_EXCLUDED)
    return tuple(sorted(found))


def identity_faults(
    profile: Mapping[str, Any],
    batch: Mapping[str, Any],
    as_of: str,
) -> tuple[R, ...]:
    """Ways the export differs from the described register."""
    found = set(contamination(profile, batch))
    for key, code in (
        ("register_id", R.RECOVERY_REGISTER_MISMATCH),
        ("custodian_ref", R.RECOVERY_CUSTODIAN_MISMATCH),
        ("register_version", R.RECOVERY_VERSION_MISMATCH),
    ):
        if batch[key] != profile[key]:
            found.add(code)
    if parse_time(batch["exported_at"]) > parse_time(as_of):
        found.add(R.RECOVERY_EXPORT_IN_FUTURE)
    for tab in TABS:
        if batch[tab] is None or batch[tab]["title"] != profile[tab]["title"]:
            found.add(R.RECOVERY_SHEET_MISSING)
            continue
        expected, observed = profile[tab].get("sheet_id"), batch[tab].get("sheet_id")
        if expected is None or observed is None:
            found.add(R.RECOVERY_SHEET_ID_UNVERIFIED)
        elif expected != observed:
            found.add(R.RECOVERY_SHEET_ID_MISMATCH)
    return tuple(sorted(found))


def is_confirmed(profile: Mapping[str, Any], reviews: ReviewRegistry | None, as_of: str) -> bool:
    if reviews is None:
        return False
    subject = profile_digest(profile)
    return any(
        decision.decision_type == "register_confirmation"
        and decision.subject_digest == subject
        and decision.identity_ref == profile["custodian_ref"]
        and decision.role == "release_owner"
        and decision.decided_at <= as_of
        and (decision.expires is None or decision.expires > as_of)
        for decision in reviews.decisions(subject, as_of)
    )


@dataclass(frozen=True, slots=True)
class Discovery:
    """`found` is the position of the one export that is the register, or None."""

    found: int | None
    codes: tuple[R, ...]
    candidates: tuple[tuple[R, ...], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": "PENDING_REGISTER_LOOKUP" if self.found is None else "REGISTER_VERIFIED",
            "found": self.found,
            "reason_codes": [code.value for code in self.codes],
            "candidates": [[code.value for code in codes] for codes in self.candidates],
        }


def discover(
    profile: Mapping[str, Any] | None,
    batches: Sequence[Mapping[str, Any]],
    reviews: ReviewRegistry | None,
    as_of: str,
    *,
    sheet_faults: Sequence[tuple[R, ...]] | None = None,
) -> Discovery:
    """Pick the authoritative register, or say why none can be picked.

    Copies of one register are common, so two matches are as unresolved as none.
    """
    parse_time(as_of)
    checked = [check_batch(batch) for batch in batches]
    if profile is None:
        return Discovery(
            None,
            (R.RECOVERY_PROFILE_MISSING,),
            tuple(contamination(None, batch) for batch in checked),
        )
    described = check_profile(profile)
    manifests = (identity_faults(described, batch, as_of) for batch in checked)
    observations = sheet_faults if sheet_faults is not None else [()] * len(checked)
    faults = tuple(
        tuple(sorted(set(a) | set(b))) for a, b in zip(manifests, observations, strict=True)
    )
    matching = {batch_key(b): i for i, b in reversed(list(enumerate(checked))) if not faults[i]}
    versions: dict[str, set[tuple[str, str]]] = {}
    for batch, fault in zip(checked, faults, strict=True):
        if not fault:
            file = batch["file"]
            versions.setdefault(file["revision"], set()).add((batch_key(batch), file["digest"]))
    codes: set[R] = set()
    if not is_confirmed(described, reviews, as_of):
        codes.add(R.RECOVERY_REGISTER_UNCONFIRMED)
    if not matching:
        codes.add(R.RECOVERY_REGISTER_MISMATCH)
    if len(matching) > 1:
        codes.add(R.RECOVERY_REGISTER_AMBIGUOUS)
    if any(len(identities) > 1 for identities in versions.values()):
        codes.add(R.RECOVERY_REVISION_CONFLICT)
    found = None if codes else next(iter(matching.values()))
    return Discovery(found, tuple(sorted(codes)), faults)
