"""Execute an explicitly admitted public vector set, using library verification only."""

from __future__ import annotations

import hashlib
import platform
from collections.abc import Callable, Mapping
from functools import partial
from typing import Any

from oc.core.canonical import digest_object, loads
from oc.core.contracts import SourceRef, check_version, parse_time
from oc.core.errors import OcError, Reason
from oc.core.schema import validate
from oc.crypto.access import EvidenceAccess
from oc.crypto.library import Verifier
from oc.crypto.proofs import assess_vectors
from oc.crypto.support import MATCHES, Shelf

MAX_CORPUS = 1024 * 1024
_FORMATS = {
    "sha256-raw-hex-v1": ("hash", {"name": "FIPS 180-4", "revision": "2015-08"}),
    "ed25519-raw-hex-v1": ("ed25519", {"name": "RFC 8032 / Ed25519", "revision": "2017-01"}),
}


def vector_subject(record: Mapping[str, Any]) -> str:
    fields = (
        "set_id",
        "synthetic",
        "card_id",
        "source",
        "specification",
        "input_format",
        "rights",
        "private_material",
    )
    return digest_object("crypto.vector_input", {name: record[name] for name in fields})


def _approval(record: Mapping[str, Any], shelf: Shelf, access: EvidenceAccess) -> tuple[str, ...]:
    data, state, _ = shelf.read(record["approval"]["support"])
    if state != MATCHES or data is None:
        return ()
    approval = loads(data)
    check_version(approval)
    validate(approval, "v1/crypto/vector_execution_approval.schema.json")
    issued = parse_time(approval["issued_at"])
    now = parse_time(access.as_of)
    if (
        approval["subject_digest"] != vector_subject(record)
        or approval["policy_revision"] != access.revision
        or approval["audience"] != access.audience
        or not issued <= now < parse_time(approval["expires"])
    ):
        return ()
    if access.reviews is None:
        raise OcError(Reason.AUTHORITY_UNPROVEN, "the owner grant is missing")
    digest = record["approval"]["support"]["digest"]
    grants = {
        review.receipt_digest
        for review in access.reviews.decisions(digest, access.as_of)
        if review.decision_type == "rights_grant"
        and review.role == "release_owner"
        and review.subject_digest == digest
        and issued <= parse_time(review.decided_at) <= now
        and (review.expires is None or now < parse_time(review.expires))
    }
    if not grants:
        raise OcError(Reason.AUTHORITY_UNPROVEN, "the exact vector grant is unconfirmed")
    return tuple(sorted(grants))


def execute_vectors(
    record: Any,
    shelf: Shelf,
    access: EvidenceAccess,
    verifier: Verifier | None = None,
) -> dict[str, Any]:
    """The corpus is opened only after metadata, scoped approval and rights checks."""
    check_version(record)
    validate(record, "v1/crypto/vector_set.schema.json")
    admission = assess_vectors(record | {"run": None}, shelf)
    report: dict[str, Any] = {
        "schema_version": "1.0",
        "set_id": record["set_id"],
        "state": "UNKNOWN",
        "record_digest": digest_object("vector_set", record),
        "cases": [],
        "library": None,
        "security": "NOT_ESTABLISHED",
    }
    if admission["use"] != "ADMITTED":
        state = "REFUSED" if admission["use"] == "REFUSED" else "UNKNOWN"
        return report | {"state": state, "reason": "VECTOR_ADMISSION_" + admission["use"]}
    form = record["input_format"]
    supported = _FORMATS.get(form)
    if supported is None or supported != (record["card_id"], record["specification"]):
        return report | {"reason": "UNSUPPORTED_VECTOR_FORMAT_OR_SPECIFICATION"}
    source = SourceRef.from_dict(record["source"])
    if source.kind != "dataset":
        return report | {"state": "REFUSED", "reason": "VECTOR_DATASET_REQUIRED"}
    try:
        grants = _approval(record, shelf, access)
        if not grants:
            return report | {"reason": "VECTOR_APPROVAL_SCOPE_OR_TIME"}
        if form == "ed25519-raw-hex-v1" and (
            verifier is None or "Ed25519" not in verifier.algorithms
        ):
            return report | {"reason": "VECTOR_BACKEND_UNAVAILABLE"}
        data, rights = access.read(source)
        if len(data) > MAX_CORPUS:
            raise OcError(Reason.SOURCE_TOO_LARGE, "vector corpus exceeds the local bound")
        corpus = loads(data)
        check_version(corpus)
        schema = "hash_vectors" if form == "sha256-raw-hex-v1" else "signature_vectors"
        validate(corpus, f"v1/crypto/{schema}.schema.json")
        case_ids = {row["case_id"] for row in corpus["cases"]}
        if len(case_ids) != len(corpus["cases"]):
            raise OcError(Reason.DUPLICATE_ID, "duplicate vector case identifier")
    except OcError as error:
        state = (
            "UNKNOWN"
            if error.code
            in (Reason.RIGHTS_UNKNOWN, Reason.SOURCE_MISSING, Reason.AUTHORITY_UNPROVEN)
            else "REFUSED"
        )
        return report | {"state": state, "reason": str(error.code)}
    verify_case: Callable[[Mapping[str, Any]], bool]
    if form == "sha256-raw-hex-v1":
        library = {"name": "hashlib.sha256", "version": platform.python_version()}
        verify_case = _hash_case
    elif verifier is not None:
        library = {"name": verifier.name, "version": verifier.version}
        verify_case = partial(_signature_case, verifier)
    else:
        return report | {"reason": "VECTOR_BACKEND_UNAVAILABLE"}
    try:
        rows = [
            {"case_id": case["case_id"], "matched": verify_case(case)}
            for case in sorted(corpus["cases"], key=lambda row: row["case_id"])
        ]
    except Exception:
        # A provider exception may contain input data and is never part of a receipt.
        return report | {"reason": "VECTOR_BACKEND_ERROR"}
    passed = sum(row["matched"] is True for row in rows)
    return report | {
        "state": "PASSED" if passed == len(rows) else "FAILED",
        "reason": None if passed == len(rows) else "VECTOR_MISMATCH",
        "source_digest": source.digest,
        "source_revision": source.revision,
        "approval_digest": record["approval"]["support"]["digest"],
        "approval_receipts": list(grants),
        "rights_decisions": list(rights),
        "library": library,
        "cases": rows,
        "passed": passed,
        "failed": len(rows) - passed,
    }


def _hash_case(case: Mapping[str, Any]) -> bool:
    return hashlib.sha256(bytes.fromhex(case["message_hex"])).digest() == bytes.fromhex(
        case["digest_hex"]
    )


def _signature_case(verifier: Verifier, case: Mapping[str, Any]) -> bool:
    valid = verifier.verify(
        "Ed25519",
        bytes.fromhex(case["public_key_hex"]),
        bytes.fromhex(case["message_hex"]),
        bytes.fromhex(case["signature_hex"]),
    )
    return valid is case["valid"]
