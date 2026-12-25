"""Canonical JSON and digests.

The format is a strict subset of RFC 8785 (JCS): UTF-8, no insignificant
whitespace, members sorted by key. Three restrictions remove every case where
implementations differ: keys are ASCII, numbers are integers within the exact
range of a double, and duplicate keys are refused. Write a decimal quantity as
an integer in a named unit (`max_cost_microusd`) or as a string.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, NoReturn

from oc.core.errors import OcError, Reason

MAX_SAFE_INTEGER = 2**53 - 1
MAX_DOCUMENT_BYTES = 8 * 1024 * 1024
MAX_DEPTH = 64
DIGEST_PATTERN = re.compile(r"sha256:[0-9a-f]{64}")

type Json = dict[str, Any] | list[Any] | str | int | bool | None


def _check(value: Any, where: str, depth: int) -> None:
    if depth > MAX_DEPTH:
        raise OcError(Reason.NOT_CANONICAL, f"nesting is deeper than {MAX_DEPTH}", where=where)
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise OcError(Reason.NOT_CANONICAL, "unpaired surrogate", where=where) from None
        return
    if isinstance(value, int):
        if abs(value) > MAX_SAFE_INTEGER:
            raise OcError(Reason.NOT_CANONICAL, "integer is outside the exact range", where=where)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or not key.isascii():
                raise OcError(Reason.NOT_CANONICAL, "object keys must be ASCII", where=where)
            _check(item, f"{where}/{key}", depth + 1)
        return
    if isinstance(value, list | tuple):
        for index, item in enumerate(value):
            _check(item, f"{where}/{index}", depth + 1)
        return
    raise OcError(
        Reason.NOT_CANONICAL, f"{type(value).__name__} has no canonical form", where=where
    )


def canonical_bytes(value: Any) -> bytes:
    """The one byte representation of `value`, or NOT_CANONICAL."""
    _check(value, "", 0)
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return text.encode("utf-8")


def pretty(value: Any) -> str:
    """Deterministic, readable output for people. Digests never use this form."""
    _check(value, "", 0)
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def digest_bytes(data: bytes) -> str:
    """Digest of a file exactly as stored. Equal to `sha256sum`."""
    return "sha256:" + hashlib.sha256(data).hexdigest()


def digest_object(kind: str, value: Any) -> str:
    """Digest of a contract object, separated by kind.

    The prefix stops an object of one kind from standing in for another that
    has the same members.
    """
    if not re.fullmatch(r"[a-z][a-z0-9_.]*", kind):
        raise ValueError(f"invalid digest kind {kind!r}")
    return digest_bytes(f"oc:v1:{kind}\n".encode() + canonical_bytes(value))


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise OcError(Reason.DUPLICATE_KEY, "an object repeats a key")
        result[key] = value
    return result


def _no_float(_: str) -> NoReturn:
    raise OcError(Reason.NOT_CANONICAL, "only integers are allowed as numbers")


def loads(data: bytes) -> Any:
    """Parse JSON strictly. Refuses anything without a canonical form."""
    if len(data) > MAX_DOCUMENT_BYTES:
        raise OcError(Reason.INVALID_JSON, f"document exceeds {MAX_DOCUMENT_BYTES} bytes")
    try:
        value = json.loads(
            data.decode("utf-8"),
            object_pairs_hook=_no_duplicates,
            parse_float=_no_float,
            parse_constant=_no_float,
        )
    except (UnicodeDecodeError, ValueError, RecursionError):
        # The parser's message can quote the input, so it is not passed on.
        raise OcError(Reason.INVALID_JSON, "not valid UTF-8 JSON") from None
    _check(value, "", 0)
    return value


def load_file(path: Path) -> Any:
    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_DOCUMENT_BYTES + 1)
    except OSError:
        raise OcError(Reason.SOURCE_MISSING, "file cannot be read", where=path.name) from None
    return loads(data)
