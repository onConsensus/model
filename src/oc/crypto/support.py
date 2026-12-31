"""What the crypto readers share: the catalog and the supporting files."""

from __future__ import annotations

from collections.abc import Mapping
from functools import cache
from pathlib import Path
from typing import Any

from oc.core.errors import OcError, Reason
from oc.core.paths import read_verified
from oc.crypto.reasons import CryptoReason
from oc.systems.catalog import Catalog, load_catalog

DATA = Path(__file__).resolve().parent / "data"
MATCHES, NOT_CHECKED, MISSING, INVALID = "MATCHES", "NOT_CHECKED", "MISSING", "INVALID"
SEVERITY = (MATCHES, NOT_CHECKED, MISSING, INVALID)


@cache
def catalog() -> Catalog:
    return load_catalog(DATA)


class Shelf:
    """The supporting files, looked up below one folder. No folder: nothing is checked."""

    def __init__(self, root: Path | None = None) -> None:
        self._root = root

    def check(self, support: Mapping[str, str] | None) -> tuple[str, list[str]]:
        _, state, codes = self.read(support)
        return state, codes

    def read(self, support: Mapping[str, str] | None) -> tuple[bytes | None, str, list[str]]:
        """Return authorized local bytes only when their digest matches."""
        if support is None:
            return None, MISSING, [CryptoReason.CRYPTO_SUPPORT_NOT_RECORDED]
        if self._root is None:
            return None, NOT_CHECKED, [CryptoReason.CRYPTO_SUPPORT_NOT_CHECKED]
        try:
            data = read_verified(self._root, support["path"], support["digest"])
        except OcError as error:
            if error.code == Reason.DIGEST_MISMATCH:
                return None, INVALID, [CryptoReason.CRYPTO_SUPPORT_CHANGED]
            if error.code == Reason.SOURCE_MISSING:
                return None, MISSING, [CryptoReason.CRYPTO_SUPPORT_MISSING]
            raise
        return data, MATCHES, []

    def check_all(self, *supports: Mapping[str, str] | None) -> tuple[str, list[str]]:
        """The worst state among several files."""
        found = [self.check(item) for item in supports]
        state = max((state for state, _ in found), key=SEVERITY.index, default=MISSING)
        return state, [code for _, codes in found for code in codes]


def primitive(record: Mapping[str, Any], *groups: str) -> list[str]:
    """Reasons why the primitive or its specification is not pinned down.

    `groups` are the parts of the catalog that this kind of record can be about.
    """
    codes: list[str] = []
    if record["card_id"] is None:
        codes.append(CryptoReason.CRYPTO_PRIMITIVE_UNKNOWN)
    else:
        card = catalog().cards.get(record["card_id"])
        if card is None or (groups and card.node_id not in groups):
            raise OcError(
                CryptoReason.CRYPTO_REFERENCE_UNKNOWN,
                "no primitive of this kind has this name",
                where="/card_id",
            )
    if "specification" in record and record["specification"] is None:
        codes.append(CryptoReason.CRYPTO_SPECIFICATION_UNKNOWN)
    return codes
