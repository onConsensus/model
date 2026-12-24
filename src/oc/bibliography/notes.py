"""Method, assumptions, scope, results and limitations, attached only with support."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from oc.bibliography.library import Library
from oc.bibliography.places import Place, place
from oc.bibliography.reasons import BibliographyReason as R
from oc.core.contracts import check_version
from oc.core.errors import OcError, Reason
from oc.core.schema import validate


@dataclass(frozen=True, slots=True)
class Note:
    """A summary in someone's own words. It is never a quotation.

    `basis` is STATED when a person reports what the source says, and INFERRED
    for a conclusion or for anything a machine wrote.
    """

    note_id: str
    version: str
    kind: str
    text: str
    basis: str
    origin: str
    author: str
    places: tuple[Place, ...]
    digest: str
    targets: tuple[str, ...]

    @property
    def interpretation(self) -> bool:
        return self.origin == "machine" or self.basis == "INFERRED"


def read_notes(document: Any, library: Library) -> tuple[Note, ...]:
    """Every note must name a known version, an exact place and the bytes it was read from."""
    check_version(document)
    validate(document, "v1/bibliography/notes.schema.json")
    result: dict[str, Note] = {}
    for item in document["notes"]:
        name = item["note_id"]

        def refuse(detail: str, name: str = name) -> OcError:
            return OcError(R.BIBLIOGRAPHY_ANNOTATION_UNSUPPORTED, detail, where=name)

        if name in result:
            raise OcError(Reason.DUPLICATE_ID, "note_id is repeated", where=name)
        if item["version"] not in library.versions:
            raise refuse("the library has no such version")
        held = library.holdings.get(item["version"])
        if held is None or held.source.digest != item["digest"]:
            raise refuse("the note was not made from the held copy of this version")
        if item["origin"] == "machine" and item["basis"] != "INFERRED":
            raise refuse("text written by a machine is an interpretation")
        result[name] = Note(
            name, item["version"], item["kind"], item["text"], item["basis"], item["origin"],
            item["author"], tuple(place(p) for p in item["places"]), item["digest"],
            tuple(item["targets"]),
        )  # fmt: skip
    return tuple(result.values())
