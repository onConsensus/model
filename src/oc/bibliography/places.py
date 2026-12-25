"""Where in a work something is, as its readers would say it."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from oc.bibliography.reasons import BibliographyReason as R
from oc.core.errors import OcError

# Kinds in the order a combined reference is written.
KINDS = {
    "page": r"pp?\.?|pages?",
    "chapter": r"ch(?:ap(?:ter)?)?\.?",
    "section": r"§§?|sect?(?:ions?)?\.?",
    "appendix": r"app(?:endix)?\.?",
    "theorem": r"th(?:eore)?ms?\.?",
    "lemma": r"lem(?:ma)?s?\.?",
    "definition": r"def(?:inition)?s?\.?",
    "algorithm": r"alg(?:orithm)?s?\.?",
    "figure": r"fig(?:ure)?s?\.?",
    "table": r"tab(?:le)?s?\.?",
    "equation": r"eq(?:uation|n)?s?\.?",
    "line": r"lines?",
    "field": r"field",
}
_VALUE = r"\(?([A-Za-z]?\d+(?:[.:]\d+)*[a-z]?|[A-Z](?:\.\d+)*|[IVXLC]+)\)?"
_PATTERN = re.compile(
    "|".join(
        # A page count ("12 pp") follows its number, so it is never read as a page.
        rf"(?<![\w.])(?P<{kind}>(?i:{words}))\s*{_VALUE}(?:\s*(?:–|—|-|to)\s*{_VALUE})?(?!\w)"
        for kind, words in KINDS.items()
        if kind != "field"
    )
)


@dataclass(frozen=True, slots=True, order=True)
class Place:
    """`first` and `last` are equal for a single place."""

    kind: str
    first: str
    last: str

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "first": self.first, "last": self.last}

    def __str__(self) -> str:
        return f"{self.kind} {self.first}" + (f"–{self.last}" if self.last != self.first else "")


def _place(kind: str, first: str, last: str | None) -> Place:
    last = last or first
    if first.isdigit() and last.isdigit() and int(last) < int(first):
        if kind != "page" or len(last) >= len(first):
            raise OcError(R.BIBLIOGRAPHY_PLACE_INVALID, "a range ends before it starts")
        last = first[: len(first) - len(last)] + last  # "pp. 382–91" means 382–391
        if int(last) < int(first):
            raise OcError(R.BIBLIOGRAPHY_PLACE_INVALID, "a range ends before it starts")
    return Place(kind, first, last)


def find_places(text: str) -> tuple[Place, ...]:
    """Every place that the text names, in order, without repeats."""
    found = []
    for match in _PATTERN.finditer(text):
        kind, word = next((k, w) for k, w in match.groupdict().items() if w)
        if word.lower() in ("app", "alg", "tab", "th", "def", "ch"):
            continue  # without a period these are ordinary words or names
        at = match.re.groupindex[kind]
        try:
            found.append(_place(kind, match[at + 1], match[at + 2]))
        except OcError:  # "Table 3-1" is one number, and "pp. 90–80" matches nothing
            whole = f"{match[at + 1]}-{match[at + 2]}"
            found.append(Place(kind, whole, whole))
    return tuple(dict.fromkeys(found))


def place(data: dict[str, Any]) -> Place:
    """A place from a document whose schema was already checked."""
    if data["kind"] == "field":
        return Place("field", data["first"], data["last"])
    return _place(data["kind"], data["first"], data["last"])
