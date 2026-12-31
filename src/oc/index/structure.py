"""Conservative structural extraction from masked Markdown and HTML."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from html.parser import HTMLParser

_HEADING = re.compile(r" {0,3}(#{1,6})[ \t]+(.+?)\s*#*\s*$")
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
_DIVIDER = re.compile(r" *\|?\s*:?-{3,}:?(?:\s*\|\s*:?-{3,}:?)+\s*\|? *$")
_FIGURE = re.compile(r" {0,3}!\[[^\]\n]*\]\([^\n]+?\)(?:\s*\{#([\w.-]+)\})?\s*$")
_ATTRIBUTE = re.compile(r"""\s+([^\s=<>/]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|[^\s>]+))?""")
_ANCHOR = re.compile(r" {0,3}\{:\s*#([\w.-]+)\s*\}\s*$")
_NOTE = re.compile(r" {0,3}\[\^([^\]\s]+)\]:")
_INACTIVE_HTML = re.compile(r"<(pre|code|script|style)\b[^>]*>.*?</\1\s*>", re.I | re.S)
_NOTE_USE = re.compile(r"(?<!\\)\[\^([^\]\s]+)\]")
_DESTINATION = re.compile(r"\]\(\s*<?([^\s)>]+(?:\([^()\s]*\)[^\s)>]*)*)")
_ALIASES = {
    "abstract": "abstract",
    "summary": "abstract",
    "introduction": "introduction",
    "background": "background",
    "related work": "background",
    "methods": "methods",
    "methodology": "methods",
    "materials and methods": "methods",
    "experimental setup": "methods",
    "results": "results",
    "findings": "results",
    "discussion": "discussion",
    "limitations": "limitations",
    "threats to validity": "limitations",
    "conclusion": "conclusion",
    "conclusions": "conclusion",
    "references": "references",
    "bibliography": "references",
    "reproducibility": "reproducibility",
    "data availability": "reproducibility",
    "code availability": "reproducibility",
}


@dataclass(frozen=True, slots=True)
class Block:
    kind: str
    start: int
    end: int
    anchor: str = ""


@dataclass(frozen=True, slots=True)
class Declaration:
    kind: str
    anchor: str
    value: str
    line: int


@dataclass(frozen=True, slots=True)
class Structure:
    blocks: tuple[Block, ...] = ()
    declarations: tuple[Declaration, ...] = ()
    citations: tuple[tuple[int, str], ...] = ()
    invalid_notes: tuple[int, ...] = ()
    invalid_visuals: tuple[int, ...] = ()


def mask_fences(text: str) -> str:
    """Blank fenced code, including unterminated fences, preserving offsets."""
    fence = ""
    lines = []
    for line in text.split("\n"):
        match = _FENCE.fullmatch(line)
        if fence:
            lines.append(" " * len(line))
            if (
                match
                and match[1][0] == fence[0]
                and len(match[1]) >= len(fence)
                and not match[2].strip()
            ):
                fence = ""
        elif match:
            fence = match[1]
            lines.append(" " * len(line))
        else:
            lines.append(line)
    return "\n".join(lines)


def _heading(text: str) -> str:
    label = unicodedata.normalize("NFKC", text).casefold().strip()
    label = re.sub(r"^\d+(?:\.\d+)*\.?\s+", "", label)
    return _ALIASES.get(label, "other_section")


def _citations(lines: list[str]) -> tuple[tuple[tuple[int, str], ...], tuple[int, ...]]:
    definitions: dict[str, list[list[tuple[int, str]]]] = {}
    uses: list[tuple[int, str]] = []
    active: list[tuple[int, str]] | None = None
    for line, text in enumerate(lines, 1):
        if note := _NOTE.match(text):
            active = [(line, text[note.end() :])]
            definitions.setdefault(note[1], []).append(active)
        elif active is not None and text.startswith(("    ", "\t")):
            active.append((line, text))
        else:
            active = None
            uses.extend((line, use) for use in _NOTE_USE.findall(text))
    found: list[tuple[int, str]] = []
    invalid: set[int] = set()
    for key in sorted(definitions):
        blocks = definitions[key]
        if len(blocks) != 1:
            invalid.update(block[0][0] for block in blocks)
            continue
        links = [(line, match[1]) for line, text in blocks[0]
                 for match in _DESTINATION.finditer(text)]  # fmt: skip
        if not links:
            invalid.add(blocks[0][0][0])
        found.extend(links)
    invalid.update(line for line, note in uses if len(definitions.get(note, ())) != 1)
    return tuple(sorted(set(found))), tuple(sorted(invalid))


class _Visuals(HTMLParser):
    """Match paired visual elements and retain the lines of quoted attributes."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.open: list[tuple[str, int, str, list[Declaration]]] = []
        self.blocks: list[Block] = []
        self.declarations: list[Declaration] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in ("figure", "table"):
            return
        start, _ = self.getpos()
        token = self.get_starttag_text() or ""
        ids = [value for name, value in attrs if name == "id" and value is not None]
        anchor = ids[0] if len(ids) == 1 and re.fullmatch(r"[\w.-]{1,120}", ids[0]) else ""
        declarations = [
            Declaration(tag, f"@{start}", match[2] or match[3] or "",
                        start + token.count("\n", 0, match.start(1)))
            for match in _ATTRIBUTE.finditer(token) if match[1].lower() == "data-source"
        ]  # fmt: skip
        self.open.append((tag, start, anchor, declarations))

    def handle_endtag(self, tag: str) -> None:
        if not self.open or self.open[-1][0] != tag:
            return
        _, start, anchor, declarations = self.open.pop()
        self.blocks.append(Block(tag, start, self.getpos()[0], anchor))
        self.declarations.extend(declarations)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # A self-closing visual element has no figure or table content.
        pass


def read_structure(text: str, *, markdown: bool) -> Structure:
    """Extract locations and explicit declarations without retaining visible text."""
    text = _INACTIVE_HTML.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), text)
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    visuals = _Visuals()
    visuals.feed(text)
    visuals.close()
    blocks = visuals.blocks
    if markdown:
        headings = [
            (i, len(m[1]), _heading(m[2]))
            for i, line in enumerate(lines, 1)
            if (m := _HEADING.fullmatch(line))
        ]
        stack: list[tuple[int, int, str]] = []
        for i, level, kind in headings:
            while stack and stack[-1][1] >= level:
                first, _, prior = stack.pop()
                blocks.append(Block(prior, first, i - 1))
            stack.append((i, level, kind))
        blocks.extend(Block(kind, i, len(lines)) for i, _, kind in stack)
        for i, line in enumerate(lines):
            if image := _FIGURE.fullmatch(line):
                blocks.append(Block("figure", i + 1, i + 1, image[1] or ""))
            if i and "|" in lines[i - 1] and _DIVIDER.fullmatch(line):
                end = i + 1
                while end < len(lines) and "|" in lines[end] and lines[end].strip():
                    end += 1
                anchor = _ANCHOR.fullmatch(lines[end]) if end < len(lines) else None
                blocks.append(Block("table", i, end, anchor[1] if anchor else ""))
    citations, invalid = _citations(lines) if markdown else ((), ())
    return Structure(
        tuple(sorted(blocks, key=lambda b: (b.start, b.end, b.kind, b.anchor))),
        tuple(visuals.declarations),
        citations,
        invalid,
        tuple(sorted({start for _, start, _, _ in visuals.open})),
    )
