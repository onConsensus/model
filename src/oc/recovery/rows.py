"""Read exported rows without changing them."""

from __future__ import annotations

import csv
import io
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from oc.core.canonical import digest_object
from oc.core.contracts import parse_time
from oc.core.errors import OcError, Reason
from oc.recovery.reasons import RecoveryReason as R


@dataclass(slots=True)
class Row:
    """One row. Identifiers stay exactly as written; keys are for comparison only."""

    tab: str
    number: int  # as the sheet shows it: the header is row 1
    raw_digest: str
    record_id: str = ""
    aliases: tuple[str, ...] = ()
    kind: str = ""
    author: str = ""
    recorded_at: str = ""
    resource_id: str | None = None
    corrects: str | None = None
    supersedes: str | None = None
    evidence_ids: tuple[str, ...] = ()
    destination: str | None = None
    url_key: str | None = None
    source_key: str | None = None
    claim_key: str | None = None
    disposition: str = "candidate"
    codes: set[R] = field(default_factory=set)
    related: set[tuple[str, str]] = field(default_factory=set)

    def hold(self, code: R) -> None:
        """Set aside for a person. A rejected row stays rejected."""
        self.codes.add(code)
        if self.disposition != "rejected":
            self.disposition = "pending"

    def reject(self, code: R) -> None:
        self.codes.add(code)
        self.disposition = "rejected"

    def to_dict(self) -> dict[str, Any]:
        return {
            "tab": self.tab,
            "row": self.number,
            "record_id": self.record_id,
            "aliases": list(self.aliases),
            "raw_digest": self.raw_digest,
            "disposition": self.disposition,
            "reason_codes": sorted(code.value for code in self.codes),
            "destination": self.destination,
            "source_key": self.source_key,
            "claim_key": self.claim_key,
            "url_key": self.url_key,
            "resource_id": self.resource_id,
            "corrects": self.corrects,
            "supersedes": self.supersedes,
            "evidence_ids": list(self.evidence_ids),
            "author": self.author,
            "recorded_at": self.recorded_at,
            "related": [
                {"relation": relation, "record_id": name} for relation, name in sorted(self.related)
            ],
        }


def read_table(data: bytes) -> tuple[list[str], list[tuple[int, list[str]]]]:
    """The header and every non-empty row with its number in the sheet."""
    try:
        rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True))
    except (UnicodeDecodeError, csv.Error):
        raise OcError(Reason.SCHEMA_INVALID, "the export is not valid UTF-8 CSV") from None
    if not rows:
        return [], []
    return rows[0], [(n, row) for n, row in enumerate(rows[1:], start=2) if any(row)]


def near_key(text: str) -> str:
    """Equal for identifiers that a person could mistake for each other."""
    return re.sub(r"[\s_-]+", "-", unicodedata.normalize("NFKC", text).strip().casefold())


def _url(text: str) -> str:
    """Normalise only what cannot change the target: scheme, host, port, fragment."""
    try:
        parts = urlsplit(text.strip())
        host, port = (parts.hostname or "").lower(), parts.port
    except ValueError:
        return text.strip()
    if not parts.scheme or not host:
        return text.strip()
    if port in (None, {"http": 80, "https": 443}.get(parts.scheme.lower())):
        authority = host
    else:
        authority = f"{host}:{port}"
    query = f"?{parts.query}" if parts.query else ""
    return f"{parts.scheme.lower()}://{authority}{parts.path or '/'}{query}"


def _names(text: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(n.strip() for n in re.split(r"[;,\n]", text) if n.strip()))


def read_row(tab: str, number: int, cells: list[str], profile: Mapping[str, Any]) -> Row:
    """Interpret one row and apply every check that needs no other row."""
    row = Row(tab, number, digest_object("recovery.row", {"tab": tab, "cells": cells}))
    columns = profile[tab]["columns"]
    if len(cells) != len(columns):
        row.reject(R.RECOVERY_ROW_MALFORMED)
        return row
    by_column = dict(zip(columns, cells, strict=True))
    roles = profile[tab]["roles"]

    def has(role: str) -> bool:
        return roles.get(role) is not None

    def cell(role: str) -> str:
        return by_column[roles[role]] if has(role) else ""

    row.record_id = cell("evidence_id" if tab == "evidence" else "resource_id")
    row.author, row.recorded_at = cell("author"), cell("recorded_at")
    row.aliases = _names(cell("aliases"))
    row.corrects = cell("corrects").strip() or None
    row.supersedes = cell("supersedes").strip() or None
    pattern = re.escape(profile["evidence_id_prefix"]) + r"[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*"
    row.evidence_ids = tuple(dict.fromkeys(re.findall(pattern, cell("result"))))
    if tab == "evidence":
        row.resource_id = cell("resource_id").strip() or None

    if has("project"):
        names = {name.casefold() for name in profile["project_names"]}
        if not cell("project").strip():
            row.hold(R.RECOVERY_PROJECT_UNSTATED)
        elif cell("project").strip().casefold() not in names:
            row.reject(R.RECOVERY_CROSS_PROJECT)
            return row
    if not row.record_id.strip():
        row.hold(R.RECOVERY_ID_MISSING)
    if (has("author") and not row.author.strip()) or (
        has("recorded_at") and not row.recorded_at.strip()
    ):
        row.hold(R.RECOVERY_PROVENANCE_MISSING)
    if row.recorded_at.strip():
        try:
            parse_time(row.recorded_at.strip())
        except OcError:
            row.hold(R.RECOVERY_TIME_INVALID)
    if cell("status").strip().casefold() in {s.casefold() for s in profile["disputed_statuses"]}:
        row.hold(R.RECOVERY_DISPUTED)
    if tab == "resources":
        kinds = {item["value"].casefold(): item["destination"] for item in profile["kinds"]}
        row.destination = kinds.get(cell("kind").strip().casefold())
        if row.destination is None:
            row.hold(R.RECOVERY_KIND_UNKNOWN)
        _identify_source(row, cell("url"), cell("source_revision"), cell("source_digest"))
        if row.source_key is not None:
            row.claim_key = digest_object(
                "recovery.claim", {"source": row.source_key, "claim": near_key(cell("claim"))}
            )
    return row


def _identify_source(row: Row, url: str, revision: str, digest: str) -> None:
    """A URL is where something was found. Only a revision or digest says what."""
    if not url.strip():
        return
    row.url_key = digest_object("recovery.url", _url(url))
    if revision.strip() or digest.strip():
        row.source_key = digest_object(
            "recovery.source",
            {"url": _url(url), "revision": revision.strip(), "digest": digest.strip().lower()},
        )
