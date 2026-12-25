"""The text of a held copy, and the only way to make a quotation.

A `Quotation` can only come from `SourceText.find`, which returns words that
stand in the source. Notes, summaries and model output have no path to it.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from oc.bibliography.places import Place, place
from oc.core.canonical import digest_bytes
from oc.core.contracts import check_version
from oc.core.errors import OcError, Reason
from oc.core.schema import validate

MAX_EXCERPT = 300
_MADE = object()


def normal(text: str) -> str:
    """The comparison rules: spaces, quotation marks, hyphens and ligatures.

    Runs of white space are one space. Curly and straight quotation marks are
    equal, and so are hyphen characters. Soft hyphens vanish. Words, case,
    dashes, digits and all other punctuation must agree.
    """
    text = unicodedata.normalize("NFKC", text.replace("…", "\u2026")).replace("\u00ad", "")
    for marks, one in (("“”„«»", '"'), ("‘’‚", "'"), ("‐‑", "-")):
        text = re.sub(f"[{marks}]", one, text)
    return " ".join(text.split())


def _lines(text: str, joined: str) -> str:
    return normal(re.sub(r"(?<=\w)[-\u2010]\s*\n\s*(?=[a-z])", joined, text))


@dataclass(frozen=True, slots=True)
class Part:
    place: Place
    heading: str
    text: str


@dataclass(frozen=True, slots=True, init=False)
class Quotation:
    """Exact words of a source, with the place and digest that prove it."""

    version: str
    place: Place
    text: str
    digest: str
    source_digest: str
    shortened: bool

    def __init__(self, token: object, source: SourceText, part: Part, text: str,
                 shortened: bool) -> None:  # fmt: skip
        if token is not _MADE:
            raise TypeError("a quotation comes from SourceText.find")
        for name, value in (
            ("version", source.version), ("place", part.place), ("text", text),
            ("digest", digest_bytes(text.encode())), ("source_digest", source.digest),
            ("shortened", shortened),
        ):  # fmt: skip
            object.__setattr__(self, name, value)


def _pattern(quote: str) -> tuple[re.Pattern[str], bool] | None:
    """Ellipses and [insertions] stand for omitted or changed words."""
    pieces = re.split(r"(\[?\s*(?:\u2026|\.\s?\.\s?\.)\s*\]?|\[[^\]]*\]\w*)", normal(quote))
    body, shortened = "", False
    for number, piece in enumerate(pieces):
        if number % 2:
            shortened = True
            body += r".{0,80}?" if re.fullmatch(r"\[[^\u2026.]*\]\w*", piece) else r".{1,2000}?"
        elif piece.strip():
            words = re.escape(piece.strip())
            body += (r"(?<!\w)" if piece.strip()[0].isalnum() else "") + words
            body += r"(?!\w)" if piece.strip()[-1].isalnum() else ""
    literal = "".join(pieces[::2])
    return (re.compile(body, re.DOTALL), shortened) if re.search(r"\w", literal) else None


class SourceText:
    """Text a person or tool extracted from exactly one held copy.

    `complete` lists the kinds of place that were fully indexed. Only for those
    does a missing entry mean that the source has no such place.
    """

    def __init__(self, document: Any) -> None:
        check_version(document)
        validate(document, "v1/citations/source_text.schema.json")
        self.version: str = document["version"]
        self.digest: str = document["digest"]
        self.scanned = document["method"] == "scan"
        self.complete = frozenset(document["complete"])
        self.parts = tuple(
            Part(place(p["place"]), p["heading"] or "", p["text"]) for p in document["parts"]
        )

    def has(self, wanted: Place) -> bool | None:
        """Whether the place exists, or None when that kind was not fully indexed."""
        names = {wanted.first, wanted.last}
        if all(self.at(Place(wanted.kind, n, n)) for n in names):
            return True
        return False if wanted.kind in self.complete else None

    def at(self, wanted: Place) -> tuple[Part, ...]:
        """The parts that a place covers. Section 3 covers section 3.2."""

        def inside(part: Part) -> bool:
            one = part.place
            if one.kind != wanted.kind:
                return False
            names = (wanted.first, wanted.last, one.first, one.last)
            if all(n.isdigit() for n in names):
                low, high, start, end = map(int, names)
                return start <= high and end >= low
            return any(one.first == n or one.first.startswith(n + ".") for n in names[:2])

        return tuple(part for part in self.parts if inside(part))

    def find(self, quote: str, parts: Sequence[Part] | None = None) -> Quotation | None:
        """The quoted words as the source has them, or None."""
        found = _pattern(quote)
        if found is None:
            return None
        pattern, shortened = found
        for part in self.parts if parts is None else parts:
            # A hyphen at a line end may belong to the word or to the line.
            for joined in ("", "-"):
                text = _lines(part.text, joined)
                if match := pattern.search(text):
                    return Quotation(_MADE, self, part, match[0], shortened)
        return None

    def run(self, quote: str) -> tuple[int, int]:
        """The longest run of the quote's words that stands together, and all its words."""
        words = normal(quote).split()
        texts = [f" {_lines(p.text, joined)} " for p in self.parts for joined in ("", "-")]
        best = 0
        for start in range(len(words)):
            while start + best < len(words) and any(
                f" {' '.join(words[start : start + best + 1])} " in t for t in texts
            ):
                best += 1
        return best, len(words)


def read_texts(documents: Sequence[Any]) -> Mapping[str, SourceText]:
    result: dict[str, SourceText] = {}
    for document in documents:
        text = SourceText(document)
        if text.version in result:
            raise OcError(Reason.DUPLICATE_ID, "two texts for one version", where=text.version)
        result[text.version] = text
    return result
