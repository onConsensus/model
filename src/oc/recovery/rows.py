"""Read exported rows without changing them."""

from __future__ import annotations

import csv
import datetime as dt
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
from oc.recovery.records import (
    HistoricalStudy,
    ResearchResource,
    ScientificEvidence,
    SourceProvenance,
    classify,
)


@dataclass(slots=True)
class Row:
    """One row. Identifiers stay exactly as written; keys are for comparison only."""

    tab: str
    number: int  # as the sheet shows it: the header is row 1
    raw_digest: str
    record_id: str = ""
    aliases: tuple[str, ...] = ()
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
    mapped_digest: str | None = None
    disposition: str = "candidate"
    codes: set[R] = field(default_factory=set)
    related: set[tuple[str, str]] = field(default_factory=set)
    resource: ResearchResource | None = None
    study: HistoricalStudy | None = None
    evidence: ScientificEvidence | None = None

    def hold(self, code: R) -> None:
        """Set aside for a person. A rejected row stays rejected."""
        self.codes.add(code)
        if self.disposition != "rejected":
            self.disposition = "pending"

    def reject(self, code: R) -> None:
        self.codes.add(code)
        self.disposition = "rejected"

    def to_dict(self) -> dict[str, Any]:
        row: dict[str, Any] = {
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
        if self.resource is not None:
            row["research_resource"] = self.resource
        if self.study is not None:
            row["historical_study"] = self.study
        if self.evidence is not None:
            row["scientific_evidence"] = self.evidence
        if self.mapped_digest is not None:
            row["mapped_digest"] = self.mapped_digest
        return row


def read_table(data: bytes) -> tuple[list[str], list[tuple[int, list[str]]]]:
    """The header and every non-empty row with its number in the sheet."""
    try:
        decoded = data.decode("utf-8-sig")
        if "\x00" in decoded:
            raise csv.Error("NUL in export")
        reader = csv.reader(io.StringIO(decoded, newline=""), strict=True)
        header = next(reader, [])
        rows = []
        for number, row in enumerate(reader, start=2):
            if number > 50_001:
                raise OcError(Reason.SOURCE_TOO_LARGE, "the tab exceeds the row limit")
            if any(row):
                rows.append((number, row))
    except (UnicodeDecodeError, csv.Error):
        raise OcError(Reason.SCHEMA_INVALID, "the export is not valid UTF-8 CSV") from None
    return header, rows


def near_key(text: str) -> str:
    """Equal for identifiers that a person could mistake for each other."""
    return re.sub(r"[\s_-]+", "-", unicodedata.normalize("NFKC", text).strip().casefold())


def _url(text: str) -> str | None:
    """Normalise only what cannot change the target: scheme, host, port, fragment."""
    try:
        parts = urlsplit(text.strip())
        host, port = (parts.hostname or "").lower(), parts.port
        if parts.username is not None or parts.password is not None:
            return None
    except ValueError:
        return None
    if (
        parts.scheme not in {"http", "https"}
        or not host
        or any(c.isspace() or ord(c) < 32 for c in text.strip())
    ):
        return None
    if ":" in host:
        host = f"[{host}]"
    if port in (None, {"http": 80, "https": 443}.get(parts.scheme.lower())):
        authority = host
    else:
        authority = f"{host}:{port}"
    query = f"?{parts.query}" if parts.query else ""
    return f"{parts.scheme.lower()}://{authority}{parts.path or '/'}{query}"


def _names(text: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(n.strip() for n in re.split(r"[;,\n]", text) if n.strip()))


def read_row(
    tab: str,
    number: int,
    cells: list[str],
    profile: Mapping[str, Any],
    exported_at: dt.datetime,
) -> Row:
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

    names = {name.strip().casefold() for name in profile["project_names"]}
    project = cell("project").strip().casefold()
    if not project:
        row.hold(R.RECOVERY_PROJECT_UNSTATED)
    elif project not in names:
        row.reject(R.RECOVERY_CROSS_PROJECT)
        return row
    mapped = {role: by_column[column] for role, column in roles.items() if column is not None}
    consumed = set(roles.values())
    row.mapped_digest = digest_object(
        "recovery.mapped_row",
        {
            "tab": tab,
            "roles": mapped,
            "unmapped": {name: value for name, value in by_column.items() if name not in consumed},
        },
    )

    row.record_id = cell("evidence_id" if tab == "evidence" else "resource_id")
    row.author, row.recorded_at = cell("author"), cell("recorded_at")
    row.aliases = _names(cell("aliases"))
    row.corrects = cell("corrects") if cell("corrects").strip() else None
    row.supersedes = cell("supersedes") if cell("supersedes").strip() else None
    result = cell("result")
    pattern = (
        r"(?<![\w.-])"
        + re.escape(profile["evidence_id_prefix"])
        + r"[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*(?![\w-])"
    )
    row.evidence_ids = tuple(dict.fromkeys(re.findall(pattern, result)))
    if tab == "evidence":
        row.resource_id = cell("resource_id") if cell("resource_id").strip() else None

    if not row.record_id.strip():
        row.hold(R.RECOVERY_ID_MISSING)
    if not row.author.strip() or not row.recorded_at.strip():
        row.hold(R.RECOVERY_PROVENANCE_MISSING)
    if row.recorded_at.strip():
        try:
            if parse_time(row.recorded_at.strip()) > exported_at:
                row.hold(R.RECOVERY_TIME_INVALID)
        except OcError:
            row.hold(R.RECOVERY_TIME_INVALID)
    if cell("status").strip().casefold() in {s.casefold() for s in profile["disputed_statuses"]}:
        row.hold(R.RECOVERY_DISPUTED)
    source = SourceProvenance(
        url=cell("url") or None,
        revision=cell("source_revision") or None,
        declared_digest=cell("source_digest") or None,
    )
    _identify_source(row, source)
    title, statement = cell("title"), cell("claim")
    domains = classify(title, statement, result, topics=cell("topics"))
    if tab == "resources":
        kinds = {item["value"].casefold(): item["destination"] for item in profile["kinds"]}
        row.destination = kinds.get(cell("kind").strip().casefold())
        if row.destination is None:
            row.hold(R.RECOVERY_KIND_UNKNOWN)
        if row.source_key is not None and statement.strip():
            row.claim_key = digest_object(
                "recovery.claim", {"source": row.source_key, "claim": statement}
            )
        if row.destination == "studies":
            row.study = HistoricalStudy(
                source=source,
                domains=domains,
                title=title,
                statement=statement,
                result=result,
                evidence_ids=list(row.evidence_ids),
            )
        else:
            row.resource = ResearchResource(
                source=source,
                domains=domains,
                title=title,
                statement=statement,
                result=result,
            )
    else:
        if row.source_key is not None and row.resource_id and result.strip():
            row.claim_key = digest_object(
                "recovery.evidence_claim",
                {"source": row.source_key, "owner": row.resource_id, "result": result},
            )
        row.evidence = ScientificEvidence(
            source=source,
            domains=domains,
            result=result,
            resource_id=row.resource_id,
        )
    return row


def _identify_source(row: Row, source: SourceProvenance) -> None:
    """Use a declared revision or a well-formed digest to identify a source."""
    url = (source["url"] or "").strip()
    revision = (source["revision"] or "").strip()
    digest = (source["declared_digest"] or "").strip().lower().removeprefix("sha256:")
    if source["declared_digest"] and not re.fullmatch(r"[0-9a-f]{64}", digest):
        row.hold(R.RECOVERY_SOURCE_DIGEST_INVALID)
        digest = ""
    if not url:
        return
    normal_url = _url(url)
    if normal_url is None:
        row.hold(R.RECOVERY_SOURCE_URL_INVALID)
        return
    row.url_key = digest_object("recovery.url", normal_url)
    if revision or digest:
        row.source_key = digest_object(
            "recovery.source", {"url": normal_url, "revision": revision, "digest": digest}
        )
    elif R.RECOVERY_SOURCE_DIGEST_INVALID not in row.codes:
        row.hold(R.RECOVERY_REVISION_UNKNOWN)
