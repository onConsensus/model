"""Reads a signature record without letting one state stand for another."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from oc.core.canonical import canonical_bytes, digest_bytes, digest_object, loads
from oc.core.contracts import check_version
from oc.core.errors import OcError, Reason
from oc.core.schema import validate
from oc.crypto.keys import Key, KeyHistory
from oc.crypto.library import Verifier
from oc.crypto.reasons import CryptoReason
from oc.crypto.signing_time import signing_window
from oc.crypto.support import INVALID, MATCHES, SEVERITY, Shelf, primitive

ENDED = {"NOT_YET_VALID", "EXPIRED", "REVOKED", "COMPROMISED"}


def object_identity(signed: str, presented: bytes | None) -> dict[str, Any]:
    """Compare the presented bytes with the digest of the signed ones."""

    def found(state: str, encoding: str | None = None) -> dict[str, Any]:
        return {"state": state, "encoding": encoding}

    if presented is None:
        return found("NOT_CHECKED")
    if digest_bytes(presented) == signed:
        return found("EXACT")
    lines = presented.replace(b"\r\n", b"\n")
    bare = lines.rstrip(b"\n")
    options = {
        "LINE_ENDINGS": (lines, lines.replace(b"\n", b"\r\n")),
        "FINAL_NEWLINE": (bare, bare + b"\n"),
    }
    try:
        value = canonical_bytes(loads(presented))
        options["CANONICAL_JSON"] = (value, value + b"\n")
    except OcError:
        pass  # Not JSON that this repository can encode.
    for encoding, candidates in options.items():
        if signed in map(digest_bytes, candidates):
            return found("SERIALIZATION_DIFFERS", encoding)
    return found("DIFFERENT")


def assess_signatures(
    record: Any,
    history: KeyHistory | None = None,
    presented: bytes | None = None,
    shelf: Shelf | None = None,
    verifier: Verifier | None = None,
) -> dict[str, Any]:
    check_version(record)
    validate(record, "v1/crypto/signature_record.schema.json")
    shelf = shelf or Shelf()
    general = primitive(record, "signature")
    ordinary = record["card_id"] in {"digital-signature", "ed25519"}
    if not ordinary and record["card_id"] is not None:
        general.append(CryptoReason.CRYPTO_SIGNATURE_SCHEME_UNSUPPORTED)
    blocked = bool(general)
    identity = object_identity(record["object"]["digest"], presented)
    general += {
        "NOT_CHECKED": [CryptoReason.CRYPTO_OBJECT_NOT_CHECKED],
        "DIFFERENT": [CryptoReason.CRYPTO_OBJECT_DIFFERS],
        "SERIALIZATION_DIFFERS": [CryptoReason.CRYPTO_SERIALIZATION_DIFFERS],
    }.get(identity["state"], [])
    exact = presented if identity["state"] == "EXACT" else None

    rows: list[dict[str, Any]] = []
    accepted: set[str] = set()
    open_keys: set[str] = set()
    seen: set[str] = set()
    names: set[str] = set()
    used = False
    for index, item in enumerate(record["signatures"]):
        where = f"/signatures/{index}"
        if item["signature_id"] in names:
            raise OcError(Reason.DUPLICATE_ID, "signature listed twice", where=where)
        names.add(item["signature_id"])
        key = None if history is None else history.keys.get(item["key_id"])
        row, checked, conflict = _signature(
            item, key, record, exact, shelf, None if blocked else verifier, where
        )
        used = used or checked
        signer = item["key_id"]
        if signer in seen:
            row["reason_codes"].append(CryptoReason.CRYPTO_KEY_REPEATED)
        seen.add(signer)
        row["reason_codes"] = sorted(set(row["reason_codes"]))
        rows.append(row)
        bad = (
            row["authenticity"] == "FAILED"
            or row["key_state"] in ENDED
            or row["purpose"] == "NOT_PERMITTED"
            or row["provenance"] == INVALID
        )
        good = (
            row["authenticity"] == "VERIFIED"
            and row["key_state"] == "VALID"
            and row["purpose"] == "PERMITTED"
            and row["provenance"] == MATCHES
        )
        if good and not conflict and not blocked:
            accepted.add(signer)
        elif not bad:
            open_keys.add(signer)

    required = record["required_keys"]
    if required is None:
        general.append(CryptoReason.CRYPTO_RULE_UNKNOWN)
        state = "UNKNOWN"
    elif len(accepted) >= required:
        state = "MET"
    elif identity["state"] in ("DIFFERENT", "SERIALIZATION_DIFFERS"):
        state = "NOT_MET"  # Nobody is recorded as having signed these bytes.
    else:
        state = "UNKNOWN" if len(accepted | open_keys) >= required else "NOT_MET"
    result = {
        "schema_version": "1.0",
        "record_id": record["record_id"],
        "record_digest": digest_object("signature_record", record),
        "history_digest": None if history is None else history.digest,
        "object_identity": identity,
        "signatures": rows,
        "requirement": {"required": required, "accepted": len(accepted), "state": state},
        "checked_with": (
            {"name": verifier.name, "version": verifier.version} if verifier and used else None
        ),
        "reason_codes": sorted(set(general)),
        "claim_truth": "NOT_ESTABLISHED",
        "peer_review": "NOT_ESTABLISHED",
        "authorization": "NOT_ESTABLISHED",
    }
    validate(result, "v1/crypto/signature_assessment.schema.json")
    return result


def _signature(
    item: Mapping[str, Any],
    key: Key | None,
    record: Mapping[str, Any],
    exact: bytes | None,
    shelf: Shelf,
    verifier: Verifier | None,
    where: str,
) -> tuple[dict[str, Any], bool, bool]:
    """One row, whether the library ran, and whether it disagrees with the record."""
    expected_algorithm = "Ed25519" if record["card_id"] == "ed25519" else None
    authenticity, codes, checked = _authenticity(
        item, key, exact, verifier, where, expected_algorithm=expected_algorithm
    )
    recorded = {"VERIFIED": "VALID", "FAILED": "INVALID"}.get(authenticity)
    conflict = checked and item["recorded_outcome"] not in (recorded, "NOT_RECORDED")
    if conflict:
        codes.append(CryptoReason.CRYPTO_RECORD_CONFLICT)
    window, timing_support, timing_codes = signing_window(item, record, key, shelf)
    codes += timing_codes
    supports = [item["support"]]
    purpose = record["purpose"]
    state, permitted, holder = "UNKNOWN", "UNKNOWN", "UNKNOWN"
    if key is None:
        codes.append(CryptoReason.CRYPTO_KEY_HISTORY_MISSING)
    else:
        if window is not None:
            state, why = key.state_at(window.end, item["time_basis"], earliest=window.start)
            codes += why
        supports += key.supports()
        if purpose is not None and key.data["purposes"] is not None:
            permitted = "PERMITTED" if purpose in key.data["purposes"] else "NOT_PERMITTED"
        if key.data["holder"] is not None:
            if key.data["holder"]["support"] is not None:
                supports.append(key.data["holder"]["support"])
                if shelf.check(key.data["holder"]["support"])[0] == MATCHES:
                    holder = "DOCUMENTED"
    if permitted == "UNKNOWN":
        codes.append(CryptoReason.CRYPTO_PURPOSE_UNKNOWN)
    if permitted == "NOT_PERMITTED":
        codes.append(CryptoReason.CRYPTO_PURPOSE_NOT_PERMITTED)
    if holder == "UNKNOWN":
        codes.append(CryptoReason.CRYPTO_HOLDER_UNKNOWN)
    provenance, why = shelf.check_all(*supports)
    provenance = max((provenance, timing_support), key=SEVERITY.index)
    row = {
        "signature_id": item["signature_id"],
        "key_id": item["key_id"],
        "authenticity": authenticity,
        "key_state": state,
        "purpose": permitted,
        "holder": holder,
        "provenance": provenance,
        "signing_window": None
        if window is None
        else {
            "not_before": window.start.isoformat().replace("+00:00", "Z"),
            "witnessed_at": window.end.isoformat().replace("+00:00", "Z"),
        },
        "reason_codes": codes + why,
    }
    return row, checked, conflict


def _authenticity(
    item: Mapping[str, Any],
    key: Key | None,
    exact: bytes | None,
    verifier: Verifier | None,
    where: str,
    *,
    expected_algorithm: str | None,
) -> tuple[str, list[str], bool]:
    if item["value"] is not None and len(item["value"]) % 2:
        raise OcError(Reason.SCHEMA_INVALID, "not whole bytes", where=f"{where}/value")
    algorithm = item["algorithm"]
    if algorithm is not None and (
        (expected_algorithm is not None and algorithm != expected_algorithm)
        or (key is not None and algorithm != key.data["algorithm"])
    ):
        return "FAILED", [CryptoReason.CRYPTO_ALGORITHM_MISMATCH], False
    if (
        verifier is not None
        and exact is not None
        and item["value"] is not None
        and key is not None
        and key.public_key is not None
        and algorithm in verifier.algorithms
    ):
        if verifier.verify(algorithm, key.public_key, exact, bytes.fromhex(item["value"])):
            return "VERIFIED", [], True
        return "FAILED", [CryptoReason.CRYPTO_SIGNATURE_FAILED], True
    if item["recorded_outcome"] == "INVALID":
        return "FAILED", [CryptoReason.CRYPTO_SIGNATURE_FAILED], False
    state = "RECORDED_ONLY" if item["recorded_outcome"] == "VALID" else "UNKNOWN"
    return state, [CryptoReason.CRYPTO_SIGNATURE_NOT_CHECKED], False
