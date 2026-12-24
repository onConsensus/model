"""A YAML subset with line numbers, enough for workflows and front matter.

The core has no dependencies, so this reads block mappings and sequences, plain
and quoted scalars, block scalars and one-level flow collections. Everything
else, such as anchors, tags and duplicate keys, is refused: a guess here would
become a wrong fact later. Scalars stay strings.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import NoReturn

from oc.core.errors import OcError
from oc.engineering.reasons import EngineeringReason as R

_KEY = re.compile(
    r"""("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^\s"'\[\]{},#&*!|>%@`-][^\n]*?|-[^\s][^\n]*?)\s*:(?:\s+(.*)|$)"""
)
_ESCAPES = {"n": "\n", "t": "\t", '"': '"', "\\": "\\", "/": "/", "0": "\0"}


@dataclass(frozen=True, slots=True)
class Node:
    """`value` is a mapping, a sequence, a string or None. `line` is 1-based."""

    value: dict[str, Node] | list[Node] | str | None
    line: int

    def get(self, *keys: str) -> Node | None:
        node: Node | None = self
        for key in keys:
            node = node.value.get(key) if node and isinstance(node.value, dict) else None
        return node

    def text(self) -> str | None:
        return self.value if isinstance(self.value, str) else None

    def mapping(self) -> dict[str, Node]:
        return self.value if isinstance(self.value, dict) else {}

    def nodes(self) -> list[Node]:
        """The items of a sequence. A lone scalar counts as a sequence of one."""
        if isinstance(self.value, list):
            return self.value
        return [self] if isinstance(self.value, str) else []


def strings(node: Node | None) -> tuple[str, ...]:
    return tuple(n.value for n in node.nodes() if isinstance(n.value, str)) if node else ()


def parse(text: str, first_line: int = 1) -> Node:
    return _Parser(text, first_line).document()


def _split(text: str, separator: str) -> list[str]:
    """Split outside quotes and brackets."""
    parts, start, quote, depth = [], 0, "", 0
    for at, char in enumerate(text):
        if quote:
            quote = "" if char == quote and text[at - 1] != "\\" else quote
        elif char in "\"'" and (at == 0 or text[at - 1] in " ,[{:"):
            quote = char
        elif char in "[{":
            depth += 1
        elif char in "]}":
            depth -= 1
        elif depth == 0 and text.startswith(separator, at):
            parts.append(text[start:at])
            start = at + len(separator)
    return [*parts, text[start:]]


def _uncomment(text: str) -> str:
    return "" if text.startswith("#") else _split(text, " #")[0].rstrip()


class _Parser:
    def __init__(self, text: str, first_line: int) -> None:
        self.lines = text.splitlines()
        self.first = first_line
        self.pos = 0

    def fail(self, detail: str) -> NoReturn:
        raise OcError(R.ENGINEERING_YAML_UNSUPPORTED, detail, where=f"line {self.line()}")

    def line(self) -> int:
        return self.first + self.pos

    def peek(self) -> tuple[int, str] | None:
        while self.pos < len(self.lines):
            raw = self.lines[self.pos]
            text = raw.lstrip(" ")
            if text.startswith("\t") and text.strip():
                self.fail("a tab is used for indentation")
            if text.strip() and not text.startswith("#"):
                return len(raw) - len(text), text.rstrip()
            self.pos += 1
        return None

    def document(self) -> Node:
        found = self.peek()
        if found == (0, "---"):
            self.pos += 1
        elif found and found[1].startswith(("--- ", "%")):
            self.fail("content on a document marker and directives are not supported")
        node = self.block(0)
        if self.peek() is not None:
            self.fail("unexpected content")
        return node

    def block(self, least: int) -> Node:
        found = self.peek()
        if found is None or found[0] < least:
            return Node(None, self.line())
        indent, text = found
        if text == "-" or text.startswith("- "):
            return self.sequence(indent)
        if _KEY.fullmatch(text):
            return self.mapping(indent)
        line = self.line()
        self.pos += 1
        return self.value(text, indent - 1, line)

    def mapping(self, indent: int) -> Node:
        line, members = self.line(), dict[str, Node]()
        while (found := self.peek()) is not None and found[0] >= indent:
            match = _KEY.fullmatch(found[1])
            if found[0] != indent or match is None:
                self.fail("expected a key at this indentation")
            key = self.scalar(match[1]) if match[1][0] in "\"'" else match[1]
            if key in members or key == "<<":
                self.fail("duplicate or merge key")
            at = self.line()
            self.pos += 1
            members[key] = self.value(match[2] or "", indent, at, in_mapping=True)
        return Node(members, line)

    def sequence(self, indent: int) -> Node:
        line, items = self.line(), list[Node]()
        while (found := self.peek()) is not None and found[0] == indent:
            text = found[1]
            if text != "-" and not text.startswith("- "):
                break
            rest = text[1:].lstrip()
            at = self.line()
            if _KEY.fullmatch(rest) or rest.startswith("- "):
                # Read "- key: value" as a mapping that starts at the key.
                inner = indent + len(text) - len(rest)
                self.lines[self.pos] = " " * inner + rest
                items.append(self.block(inner))
            else:
                self.pos += 1
                items.append(self.value(rest, indent, at))
        return Node(items, line)

    def value(self, text: str, indent: int, line: int, *, in_mapping: bool = False) -> Node:
        text = _uncomment(text)
        if not text:
            found = self.peek()
            if in_mapping and found and found[0] == indent and re.match(r"-(\s|$)", found[1]):
                return self.sequence(indent)
            return self.block(indent + 1)
        if text[0] in "|>":
            if not re.fullmatch(r"[|>][+-]?", text):
                self.fail("an indentation indicator is not supported")
            return self.literal(indent, fold=text[0] == ">")
        if text[0] in "&*!%@`":
            self.fail("anchors, aliases and tags are not supported")
        while not self.closed(text):
            if self.pos >= len(self.lines):
                self.fail("a quoted or flow value does not end")
            text += " " + _uncomment(self.lines[self.pos].strip())
            self.pos += 1
        if text[0] in "[{":
            return Node(self.flow(text, line), line)
        if text[0] not in "\"'":
            while (found := self.peek()) is not None and found[0] > indent:
                if _KEY.fullmatch(found[1]):
                    self.fail("a key follows a value")
                text += " " + _uncomment(found[1])
                self.pos += 1
        return Node(self.scalar(text), line)

    @staticmethod
    def closed(text: str) -> bool:
        if text[0] in "[{":
            return text.endswith("]" if text[0] == "[" else "}")
        if text[0] == "'":
            return bool(re.fullmatch(r"'(?:[^']|'')*'", text))
        return text[0] != '"' or bool(re.fullmatch(r'"(?:[^"\\]|\\.)*"', text))

    def flow(self, text: str, line: int) -> dict[str, Node] | list[Node]:
        inner = text[1:-1].strip()
        parts = [part.strip() for part in _split(inner, ",") if part.strip()]
        if text[0] == "[":
            return [Node(self.flow_value(part), line) for part in parts]
        members = dict[str, Node]()
        for part in parts:
            match = _KEY.fullmatch(part)
            if match is None or not match[2] or match[1] in members:
                self.fail("a flow mapping is malformed")
            members[self.scalar(match[1])] = Node(self.flow_value(match[2]), line)
        return members

    def flow_value(self, text: str) -> str:
        if text[0] in "[{&*!":
            self.fail("nested flow collections are not supported")
        return self.scalar(text)

    def scalar(self, text: str) -> str:
        if text[0] == "'":
            return text[1:-1].replace("''", "'")
        if text[0] == '"':
            return re.sub(r"\\(.)", self.escape, text[1:-1])
        return text

    def escape(self, match: re.Match[str]) -> str:
        if match[1] not in _ESCAPES:
            self.fail("an escape sequence is not supported")
        return _ESCAPES[match[1]]

    def literal(self, indent: int, *, fold: bool) -> Node:
        """A block scalar. Its line is the first content line, so offsets work."""
        line, body = self.line(), list[str]()
        while self.pos < len(self.lines):
            raw = self.lines[self.pos]
            if raw.strip() and len(raw) - len(raw.lstrip(" ")) <= indent:
                break
            body.append(raw)
            self.pos += 1
        margin = min((len(r) - len(r.lstrip(" ")) for r in body if r.strip()), default=0)
        cut = [raw[margin:] for raw in body]
        return Node((" " if fold else "\n").join(cut).rstrip(), line)
