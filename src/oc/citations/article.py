"""Find the footnotes, their uses and the quotations in an article.

This reads the Markdown the publication uses. It is not a Markdown parser: it
looks at paragraphs, footnotes, links and quotation marks, and leaves code out.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass

from oc.bibliography.places import Place, find_places
from oc.core.canonical import digest_bytes

_MARKER = re.compile(r"\[\^([^\]\s]+)\]")
_DEFINITION = re.compile(r"\[\^([^\]\s]+)\]:\s*(.*)")
_LINK = re.compile(
    r"\[((?:[^\[\]]|\[[^\[\]]*\])*)\]\(<?([^\s)>]+(?:\([^\s)]*\)[^\s)>]*)*)>?[^)]*\)"
)
_QUOTE = re.compile(r"“([^“”]+)”|(?<![\w=])\"([^\"]+)\"(?!\w)")
_CONSULTED = re.compile(
    r"\b(?:revision\s+)?(?:consulted|checked|accessed|retrieved)\b[^.;]*", re.IGNORECASE
)
_END = re.compile(r"[.!?][”\"')\]]*(?:\[\^[^\]]+\])*\s+(?=[\"“‘(\[]*[A-Z0-9])")
# "Authors, [title](address)": only a list of names, so prose is never read as one.
_WORD = r"(?:[A-Z][\w.’'-]*|d[aeiu]|del|van|von|der|den|la|le)"
_NAME = rf"{_WORD}(?:\s+{_WORD})*"
_NAMES = re.compile(
    rf"{_NAME}(?:(?:,\s+and|,|\s+and|\s+&)\s+{_NAME})*"
    r"(?:,?\s+(?:et al\.?|and (?:colleagues|others)))?,"
)
_ABBREVIATION = re.compile(r"\b(?:e\.g|i\.e|cf|et al|vs|pp?|Sec|Fig|Eq|No|Dr|Prof|St|[A-Z])\.\s+$")


@dataclass(frozen=True, slots=True)
class Quote:
    """Words in quotation marks. `notes` are the footnotes right after them."""

    text: str
    line: int
    notes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Sentence:
    """`source` is the text with its markup."""

    text: str
    start_line: int
    end_line: int
    notes: tuple[str, ...]
    quotes: tuple[Quote, ...]
    source: str


@dataclass(frozen=True, slots=True)
class Reference:
    """One link of a footnote with the words that belong to it."""

    note: str
    number: int
    line: int
    url: str | None
    label: str
    names: str
    places: tuple[Place, ...]
    years: tuple[str, ...]
    revision: int | None
    headings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Article:
    digest: str
    sentences: tuple[Sentence, ...]
    references: tuple[Reference, ...]
    repeated: tuple[tuple[str, int], ...]

    def uses(self, note: str) -> tuple[Sentence, ...]:
        return tuple(s for s in self.sentences if note in s.notes)


def plain(text: str) -> str:
    """Words without Markdown or HTML marks, on one line."""
    text = _LINK.sub(lambda m: m[1], _MARKER.sub("", text))
    text = re.sub(r"</?[A-Za-z][^<>]*>", "", text)
    text = re.sub(r"(?<!\\)[*`]|(?<!\w)_|_(?!\w)", "", text)
    return " ".join(text.split())


def _blocks(lines: list[str]) -> Iterator[tuple[int, list[str]]]:
    """Runs of non-empty lines outside front matter, comments and code."""
    at = 0
    if lines and lines[0].strip() == "---":
        at = next((i for i, line in enumerate(lines[1:], 1) if line.strip() == "---"), 0) + 1
    block: list[str] = []
    first, fence = at, ""
    for number in range(at, len(lines)):
        line = lines[number]
        mark = re.match(r"\s*(```|~~~|\$\$)", line)
        if fence or mark:
            if block:
                yield first, block
                block = []
            if mark and not fence:
                fence = "" if line.strip().count(mark[1]) > 1 else mark[1]
            elif mark and mark[1] == fence:
                fence = ""
            continue
        if not line.strip():
            if block:
                yield first, block
            block = []
            continue
        if block and _DEFINITION.match(line):
            yield first, block
            block = []
        if not block:
            first = number
        block.append(line)
    if block:
        yield first, block


def _ends(text: str) -> list[int]:
    return [m.end() for m in _END.finditer(text)
            if not _ABBREVIATION.search(text[: m.end()])] + [len(text)]  # fmt: skip


def split_sentences(text: str) -> list[tuple[int, int]]:
    """Start and end of each sentence. Its footnote markers belong to it."""
    start, result = 0, []
    for end in _ends(text):
        if text[start:end].strip():
            result.append((start, end))
        start = end
    return result


def _sentences(first: int, block: list[str]) -> Iterator[Sentence]:
    quoted = all(line.lstrip().startswith(">") for line in block)
    text = "\n".join(re.sub(r"^\s*(?:>\s?|[-*+]\s+|\d+\.\s+|#+\s+)", "", line) for line in block)

    def line_of(at: int) -> int:
        return first + 1 + text.count("\n", 0, at)

    if quoted and _MARKER.search(text):  # a displayed quotation needs no quotation marks
        notes = tuple(dict.fromkeys(_MARKER.findall(text)))
        words = plain(text).strip("“”\"' ")
        body = Quote(words, line_of(0), notes)
        yield Sentence(words, line_of(0), line_of(len(text)), notes, (body,), text)
        return
    for start, end in split_sentences(text):
        part = text[start:end]
        quotes = []
        for match in _QUOTE.finditer(part):
            after = re.search(r"((?:\[\^[^\]\s]+\]\s*)+)", part[match.end() :])
            notes = tuple(dict.fromkeys(_MARKER.findall(after[1]))) if after else ()
            quotes.append(Quote(plain(match[1] or match[2]), line_of(start + match.start()), notes))
        yield Sentence(
            plain(part), line_of(start + len(part) - len(part.lstrip())),
            line_of(start + len(part.rstrip())),
            tuple(dict.fromkeys(_MARKER.findall(part))), tuple(quotes), part,
        )  # fmt: skip


def _references(note: str, line: int, text: str) -> Iterator[Reference]:
    links = list(_LINK.finditer(text))
    cuts = [m.start() for m in links[1:]] + [len(text)]
    if not links:
        yield _reference(note, 1, line, None, "", "", text)
        return
    for number, (link, cut) in enumerate(zip(links, cuts, strict=True), 1):
        # Names stand right before the link: "A and B, [title](address), venue, year".
        before = text[links[number - 2].end() if number > 1 else 0 : link.start()]
        names = before if _NAMES.fullmatch(plain(before).rstrip('“" ')) else ""
        yield _reference(note, number, line, link[2], link[1], names, text[link.end() : cut])


def _reference(
    note: str, number: int, line: int, url: str | None, label: str, names: str, after: str
) -> Reference:
    after = _CONSULTED.sub("", after)
    said = plain(f"{label} {after}")
    revision = re.search(r"\b(?:version|revision|v)\s?(\d{1,3})\b(?!\.\d)", said)
    return Reference(
        note, number, line, url, plain(label), plain(names).strip(" ,;:"),
        find_places(said),
        tuple(dict.fromkeys(re.findall(r"(?<![\d./-])(?:19|20)\d{2}(?![\d/]|\.\d)", said))),
        int(revision[1]) if revision else None,
        tuple(q.strip(" ,.;") for m in _QUOTE.findall(plain(after)) for q in m if q),
    )  # fmt: skip


def read_article(data: bytes) -> Article:
    lines = data.decode("utf-8").replace("\r\n", "\n").split("\n")
    sentences: list[Sentence] = []
    references: list[Reference] = []
    defined: dict[str, int] = {}
    repeated = []
    for first, block in _blocks(lines):
        if match := _DEFINITION.match(block[0]):
            if match[1] in defined:
                repeated.append((match[1], first + 1))
                continue
            defined[match[1]] = first + 1
            text = " ".join([match[2], *(line.strip() for line in block[1:])])
            references += _references(match[1], first + 1, text)
        elif not re.match(r"\s*(?:<!--|\{[%:]|<(?:script|style|svg)\b)", block[0]):
            sentences += _sentences(first, block)
    return Article(digest_bytes(data), tuple(sentences), tuple(references), tuple(repeated))
