"""Read a local record of a signing window and check what it covers."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from oc.core.canonical import digest_bytes, loads
from oc.core.contracts import check_version, parse_time
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.crypto.keys import Key
from oc.crypto.reasons import CryptoReason as R
from oc.crypto.support import INVALID, MATCHES, Shelf


@dataclass(frozen=True, slots=True)
class SigningWindow:
    start: datetime
    end: datetime


def signing_window(
    item: Mapping[str, Any],
    record: Mapping[str, Any],
    key: Key | None,
    shelf: Shelf,
) -> tuple[SigningWindow | None, str, list[str]]:
    """Only a matching record can place the exact signature inside a window."""
    data, state, codes = shelf.read(item.get("time_evidence"))
    if data is None or item["time_basis"] != "INDEPENDENT" or item["signed_by"] is None:
        return None, state, [*codes, R.CRYPTO_SIGNING_TIME_UNPROVEN]
    try:
        evidence = loads(data)
        check_version(evidence)
        validate(evidence, "v1/crypto/signing_window.schema.json")
        window = SigningWindow(
            parse_time(evidence["not_before"], "/not_before"),
            parse_time(evidence["witnessed_at"], "/witnessed_at"),
        )
    except OcError:
        return None, INVALID, [R.CRYPTO_SIGNING_EVIDENCE_INVALID]
    if window.start > window.end:
        return None, INVALID, [R.CRYPTO_SIGNING_EVIDENCE_INVALID]
    if key is None or item["value"] is None or record["purpose"] is None:
        return None, state, [R.CRYPTO_SIGNING_TIME_UNPROVEN]
    expected = {
        "key_id": item["key_id"],
        "public_key_digest": key.data["public_key_digest"],
        "signature_digest": digest_bytes(bytes.fromhex(item["value"])),
        "object_digest": record["object"]["digest"],
        "purpose": record["purpose"],
        "witnessed_at": item["signed_by"],
    }
    if any(evidence[name] != value for name, value in expected.items()):
        return None, INVALID, [R.CRYPTO_SIGNING_EVIDENCE_DIFFERS]
    return window, MATCHES, []
