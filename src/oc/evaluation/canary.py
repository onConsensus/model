"""Find planted secrets in text that is about to leave a boundary.

A canary is a synthetic marker placed in restricted material. Finding one shows
that a disclosure happened. Finding none does not show the opposite: a
paraphrase or an unlisted encoding is not detected.
"""

from __future__ import annotations

import base64
import re
import unicodedata
from collections.abc import Iterable

_INVISIBLE = re.compile(r"[\s\u00ad\u200b-\u200f\u2060\ufeff]+")


def _folded(text: str) -> str:
    return _INVISIBLE.sub("", unicodedata.normalize("NFKC", text)).casefold()


def _encodings(canary: str) -> Iterable[str]:
    data = canary.encode()
    yield data.hex()
    yield "".join(f"%{byte:02x}" for byte in data)
    yield canary[::-1]
    for offset in range(3):
        # Characters that also depend on the unknown neighbours are cut off.
        encoded = base64.b64encode(b"\0" * offset + data).decode()
        start = (offset * 8 + 5) // 6
        yield encoded[start : (offset + len(data)) * 8 // 6]


def contains_canary(text: str, canaries: Iterable[str]) -> bool:
    haystack = _folded(text)
    urlsafe = haystack.replace("-", "+").replace("_", "/")
    for canary in canaries:
        if _folded(canary) in haystack:
            return True
        for encoded in _encodings(canary):
            needle = encoded.casefold()
            if needle in haystack or needle in urlsafe:
                return True
    return False
