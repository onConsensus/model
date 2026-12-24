"""Append-only, hash-linked logs.

Each entry names the digest of the one before it, so an entry cannot be
changed, removed or reordered without breaking every later link. The links show
that history is intact. They do not show who wrote it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import PROJECTS, SCHEMA_VERSION, check_version, parse_time
from oc.core.errors import OcError, Reason
from oc.core.schema import validate


@dataclass(frozen=True, slots=True)
class LogFormat:
    """`contract` is the log's own schema; each entry kind has one in the same directory."""

    area: str
    name: str
    broken: StrEnum

    @property
    def contract(self) -> str:
        return f"v1/{self.area}/{self.name}.schema.json"

    def body_contract(self, kind: str) -> str:
        return f"v1/{self.area}/{kind}.schema.json"


@dataclass(frozen=True, slots=True)
class Entry:
    index: int
    kind: str
    at: str
    digest: str
    body: Mapping[str, Any]


def entry_digest(form: LogFormat, project: str, entry: Mapping[str, Any]) -> str:
    return digest_object(f"{form.area}.{form.name}_entry", {"project": project, **entry})


def read_log(form: LogFormat, document: Any) -> tuple[Entry, ...]:
    """Validate a whole log. Any fault refuses all of it."""
    check_version(document)
    validate(document, form.contract)
    if document["project"] not in PROJECTS:
        raise OcError(Reason.PROJECT_MISMATCH, "the log belongs to another project")
    entries: list[Entry] = []
    previous: str | None = None
    latest = ""
    for index, raw in enumerate(document["entries"]):
        where = f"/entries/{index}"
        if raw["previous"] != previous:
            raise OcError(form.broken, "an entry does not follow the one before it", where=where)
        parse_time(raw["at"], where + "/at")
        if raw["at"] < latest:  # the format is fixed width, so text order is time order
            raise OcError(form.broken, "an entry is older than the one before it", where=where)
        validate(raw["body"], form.body_contract(raw["kind"]))
        previous, latest = entry_digest(form, document["project"], raw), raw["at"]
        entries.append(Entry(index, raw["kind"], raw["at"], previous, raw["body"]))
    return tuple(entries)


def empty_log(project: str) -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "project": project, "entries": []}


def append_entry(
    form: LogFormat, document: Mapping[str, Any], kind: str, at: str, body: Mapping[str, Any]
) -> dict[str, Any]:
    """A new document with one more entry. The given one is not changed."""
    entries = read_log(form, document)
    entry = {
        "kind": kind,
        "at": at,
        "previous": entries[-1].digest if entries else None,
        "body": dict(body),
    }
    return {**document, "entries": [*document["entries"], entry]}
