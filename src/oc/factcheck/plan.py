"""List what in an article needs checking, with exact lines. Nothing is rewritten."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from oc.citations.article import plain, read_article
from oc.core.canonical import digest_bytes, digest_object
from oc.core.errors import OcError, Reason

_WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve".split())}  # fmt: skip
_NUMBER = re.compile(
    r"(?<![\w.,/§#-])([-+\u2212]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|"
    rf"\b(?:{'|'.join(_WORDS)})\b)(\s?%|\s(?:percentage points?|percent|per cent)\b)?"
    r"(?![/]|,\d|\.\d)(?=$|[^\w]|(?:ns|us|[µμ]s|ms|s|min|h|d|[kmg](?:i)?b|b)(?!\w))",
    re.IGNORECASE,
)
_OF = re.compile(r"\s+(?:out\s+)?of\s+(?:the\s+|all\s+|its\s+)?", re.IGNORECASE)
STRENGTH = {"none": 0, "some": 1, "most": 2, "all": 3}
_QUANTIFIERS = {
    "all": r"all|every|always|never|none|nobody|no|entirely|guarantees?|must",
    "most": r"most|mostly|majority|usually|typically|generally|nearly all|almost all",
    "some": r"some|sometimes|occasionally|may|might|can|few|several",
}
EFFECT = {"association": 0, "comparison": 1, "causal": 2}
_EFFECTS = {
    "causal": r"caus(?:e[sd]?|ing)|leads? to|led to|results? in|resulted in|because of|due to|"
              r"prevent(?:s|ed)?|driv(?:es|en)|drove|makes?|made|forces?|forced",
    "comparison": r"lower(?:s|ed)?|reduc(?:es?|ed)|rais(?:es?|ed)|increas(?:es?|ed)|"
                  r"improv(?:es?|ed)|halv(?:es?|ed)|faster|slower|higher|fewer|less|more",
    "association": r"associated|correlat(?:es?|ed|ion)|coincid(?:es?|ed)|linked",
}  # fmt: skip
_STATISTICS = r"median|mean|average|maximum|minimum|total|worst|best|\d+th percentile"
_NEGATED = re.compile(
    r"\b(?:not|cannot|neither|nor|without|never|no|none|nobody)\b|n['’]t\b", re.IGNORECASE
)
_TESTED = re.compile(r"\b(?:significan(?:t|tly|ce)|confidence|p\s?[<=]|interval)", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Number:
    """`places` is how many decimals are shown. `of` is the denominator in "3 of 40"."""

    value: Decimal
    places: int
    percent: bool
    after: str
    of: Decimal | None = None


@dataclass(frozen=True, slots=True)
class Item:
    """One thing to check. `name` identifies a table cell or figure part."""

    kind: str
    name: str
    text: str
    start_line: int
    end_line: int
    digest: str
    notes: tuple[str, ...] = ()
    bindings: tuple[str, ...] = ()

    @property
    def item_id(self) -> str:
        body = {"digest": self.digest, "kind": self.kind, "line": self.start_line,
                "name": self.name}  # fmt: skip
        return digest_object("factcheck.item", body)[7:23]


def numbers(text: str) -> tuple[Number, ...]:
    found: list[Number] = []
    skip = -1
    for match in _NUMBER.finditer(text):
        if match.start() < skip:
            continue
        raw = match[1].replace(",", "").replace("\u2212", "-").lower()
        value = Decimal(_WORDS[raw]) if raw in _WORDS else Decimal(raw)
        end, of = match.end(), None
        if (joint := _OF.match(text, end)) and (total := _NUMBER.match(text, joint.end())):
            whole = total[1].replace(",", "").lower()
            of = Decimal(_WORDS[whole]) if whole in _WORDS else Decimal(whole)
            end = skip = total.end()
        found.append(Number(value, len(raw.partition(".")[2]), bool(match[2]),
                            (match[2] or "") + text[end : end + 60], of))  # fmt: skip
    return tuple(found)


def _strongest(patterns: dict[str, str], text: str) -> tuple[str, str] | None:
    for name, pattern in patterns.items():
        if match := re.search(rf"\b(?:{pattern})\b", text, re.IGNORECASE):
            return name, match[0].lower()
    return None


def quantifier(text: str) -> tuple[str, str] | None:
    """The strongest quantifier and the word that expresses it."""
    text = re.sub(
        r"\bno (?:more|less|fewer) than\b|\bnearly all\b|\balmost all\b",
        lambda m: "most" if "all" in m[0].lower() else " ",
        text,
        flags=re.IGNORECASE,
    )
    # "38 of all 40" names a denominator, not a scope.
    return _strongest(_QUANTIFIERS, re.sub(r"\bof all\b", "of", text, flags=re.IGNORECASE))


def effect(text: str) -> tuple[str, str] | None:
    text = re.sub(r"\b(?:more|less|fewer) than\b|\bat (?:more|less)\b", " ", text, flags=re.I)
    return _strongest(_EFFECTS, text)


def statistics(text: str) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(m.lower() for m in re.findall(rf"\b(?:{_STATISTICS})\b", text, re.I))
    )


def negated(text: str) -> bool:
    """Whether a person has to work out what the sentence denies."""
    text = re.sub(r"\bno (?:more|less|fewer) than\b", " ", text, flags=re.IGNORECASE)
    return bool(_NEGATED.search(text))


def tested(text: str) -> bool:
    """Whether the words claim a statistical result."""
    return bool(_TESTED.search(text))


def factual(text: str) -> bool:
    return bool(numbers(text) or quantifier(text) or effect(text) or tested(text))


def _cells(line: str) -> list[str]:
    return [plain(c) for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


def _tables(lines: list[str]) -> Iterator[Item]:
    at = unnamed = 0
    while at < len(lines) - 1:
        if "|" not in lines[at] or not re.fullmatch(
            r"\s*\|?[\s:|-]*-[\s:|-]*\|?\s*", lines[at + 1]
        ):
            at += 1
            continue
        end = at + 2
        while end < len(lines) and "|" in lines[end] and not lines[end].lstrip().startswith("{:"):
            end += 1
        near = " ".join(lines[end : end + 2])
        label = re.search(r"data-result-table=[\"']([^\"']+)|\{:[^}]*#([\w-]+)", near)
        unnamed += not label
        name = (label[1] or label[2]) if label else f"table-{unnamed}"
        for number in [at, *range(at + 2, end)]:
            row = "head" if number == at else str(number - at - 1)
            for column, cell in enumerate(_cells(lines[number]), 1):
                yield Item(
                    "table_cell",
                    f"{name}/{row}/{column}",
                    cell,
                    number + 1,
                    number + 1,
                    digest_bytes(cell.encode()),
                    bindings=_bindings(lines[number]),
                )
        at = end


def _bindings(text: str) -> tuple[str, ...]:
    return tuple(re.findall(r"data-result=[\"']([^\"']+)[\"']", text))


_FIGURE = re.compile(r"<figure\b[^>]*>.*?</figure>", re.DOTALL)
_IMAGE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)[^)]*\)|<img\b[^>]*>")


def _figures(text: str) -> Iterator[Item]:
    def item(kind: str, name: str, words: str, start: int, end: int) -> Item:
        first, last = text.count("\n", 0, start) + 1, text.count("\n", 0, end) + 1
        return Item(kind, name, words, first, last, digest_bytes(words.encode()))

    boxes = [(m.start(), m.end()) for m in _FIGURE.finditer(text)]
    for match in _IMAGE.finditer(text):
        source = re.search(r"src=[\"']([^\"']+)", match[0])
        alt = re.search(r"alt=[\"']([^\"']*)", match[0])
        name = match[2] or (source[1] if source else "")
        name = re.sub(r"\{\{\s*['\"]([^'\"]+)['\"][^}]*\}\}", r"\1", name).lstrip("/")
        yield item("figure", name, plain(match[1] or (alt[1] if alt else "")), *match.span())
        box = next((b for b in boxes if b[0] <= match.start() < b[1]), None)
        inside = text[box[0] : box[1]] if box else ""
        if box and (caption := re.search(r"<figcaption\b[^>]*>(.*?)</figcaption>", inside, re.S)):
            yield item("caption", name, plain(caption[1]), box[0] + caption.start(1),
                       box[0] + caption.end(1))  # fmt: skip


def _equations(text: str) -> Iterator[Item]:
    for match in re.finditer(r"\$\$(.+?)\$\$|\\\((.+?)\\\)|\\\[(.+?)\\\]", text, re.DOTALL):
        body = " ".join((match[1] or match[2] or match[3]).split())
        first = text.count("\n", 0, match.start()) + 1
        yield Item("equation", "", body, first, text.count("\n", 0, match.end()) + 1,
                   digest_bytes(body.encode()))  # fmt: skip


def live_text(data: bytes) -> str:
    """Mask front matter, comments and fenced examples while preserving line positions."""
    try:
        text = data.decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError:
        raise OcError(Reason.LOCATOR_INVALID, "the article is not UTF-8") from None
    lines = text.split("\n")
    if lines[0].strip() == "---":
        end = next((i for i, line in enumerate(lines[1:], 1) if line.strip() == "---"), None)
        if end is None:
            raise OcError(Reason.LOCATOR_INVALID, "the front matter is unterminated")
        lines[: end + 1] = [""] * (end + 1)
    fence, in_comment = "", False
    for index, line in enumerate(lines):
        mark = None if in_comment else re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if fence:
            lines[index] = " " * len(line)
            if mark and mark[1].startswith(fence) and not mark[2].strip():
                fence = ""
            continue
        if mark:
            fence = mark[1]
            lines[index] = " " * len(line)
            continue
        cursor = 0
        while cursor < len(line):
            if in_comment:
                close = line.find("-->", cursor)
                end = len(line) if close < 0 else close + 3
                line = line[:cursor] + " " * (end - cursor) + line[end:]
                cursor = end
                in_comment = close < 0
            else:
                opening = line.find("<!--", cursor)
                if opening < 0:
                    break
                cursor, in_comment = opening, True
        lines[index] = line
    return "\n".join(lines)


def read_plan(data: bytes) -> tuple[Item, ...]:
    """Tables, figures, equations and sentences, in the order of the article."""
    live = live_text(data)
    lines = live.split("\n")
    items = [*_tables(lines), *_figures(live), *_equations(live)]
    spans = [(i.start_line, i.end_line) for i in items if i.kind == "table_cell"]
    for box in _FIGURE.finditer(live):
        first = live.count("\n", 0, box.start()) + 1
        spans.append((first, first + box[0].count("\n")))
    taken = {n for first, last in spans for n in range(first, last + 1)}
    prose = re.sub(r"(?m)^ {0,3}#{1,6}[ \t].*$", "", live)
    for sentence in read_article(prose.encode()).sentences:
        if sentence.start_line in taken or sentence.text.startswith(("{:", "|", "$$")):
            continue
        source = sentence.source
        if _IMAGE.fullmatch(source.strip()):
            continue
        items.append(Item("sentence", "", sentence.text, sentence.start_line, sentence.end_line,
                          digest_bytes(sentence.text.encode()), sentence.notes,
                          _bindings(source)))  # fmt: skip
    return tuple(sorted(items, key=lambda i: i.start_line))


def find(items: tuple[Item, ...], anchor: dict[str, Any]) -> Item:
    """The one item an anchor names. A sentence is named by words that only it has."""
    kind, name = anchor["kind"], anchor["name"]
    if kind == "sentence":
        found = [i for i in items if i.kind == kind and name in i.text]
    else:
        found = [i for i in items if i.kind == kind and i.name == name]
    if len(found) != 1:
        raise OcError(Reason.LOCATOR_INVALID, "the anchor does not name exactly one item")
    return found[0]
