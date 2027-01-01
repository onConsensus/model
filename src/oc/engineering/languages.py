"""Conservative adapters for language references outside Python's AST."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from html.parser import HTMLParser
from posixpath import dirname, join, normpath, splitext
from typing import Any
from urllib.parse import urlsplit

JS_SUFFIXES = (".js", ".mjs", ".ts", ".tsx", ".mts")
NATIVE_SUFFIXES = (".rs", ".cpp", ".cc", ".cxx", ".hpp", ".hxx", ".hh", ".h")
NATIVE_SYMBOLS = {
    ".rs": re.compile(
        r"^[ \t]*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(fn|struct|enum|trait|mod)\s+(\w+)", re.M
    ),
    "cpp": re.compile(
        r"^[ \t]*(?:export\s+)?(class|struct|enum(?:\s+class)?|namespace)\s+(\w+)", re.M
    ),
}
_RUST_MOD = re.compile(r"^[ \t]*(?:pub(?:\([^)]*\))?\s+)?mod\s+(\w+)\s*;", re.M)
_CPP_INCLUDE = re.compile(r'^[ \t]*#[ \t]*include[ \t]+"([^"\n]+)"', re.M)
_C_LITERALS = re.compile(
    r'(?P<raw>r(?P<fence>#{0,32})".*?"(?P=fence)|R"(?P<tag>[^()\s]{0,16})\(.*?\)(?P=tag)")'
    r"""|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\\n])*'|`[^`]*`"""
    r"|(?P<comment>//[^\n]*|/\*.*?(?:\*/|\Z))",
    re.S,
)
_GO_BLOCK = re.compile(r"^[ \t]*import[ \t]*\(([^)]*)\)", re.M)
_GO_SINGLE = re.compile(r'^[ \t]*import[ \t]+(?:[\w.]+[ \t]+)?"([^"\n]+)"', re.M)
_GO_SPEC = re.compile(r'^[ \t]*(?:[\w.]+[ \t]+)?"([^"\n]+)"', re.M)
_RUBY_HEREDOC = re.compile(
    r"<<[-~]?(?P<quote>['\"`]?)(?P<marker>[A-Za-z_]\w*)(?P=quote)[^\n]*\n"
    r".*?^[ \t]*(?P=marker)[ \t]*$",
    re.M | re.S,
)
_RUBY_LITERAL = re.compile(r"(?s)\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|#[^\n]*")


def strict_json(data: str | bytes) -> Any:
    """Read JSON records without accepting duplicate members or non-finite numbers."""

    def unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result = dict(items)
        if len(result) != len(items):
            raise ValueError("a JSON member repeats")
        return result

    def invalid_number(token: str) -> None:
        raise ValueError(f"invalid JSON number {token}")

    return json.loads(data, object_pairs_hook=unique, parse_constant=invalid_number)


def ruby_code(text: str) -> str:
    """Mask literal blocks and comments when scanning Ruby declarations."""

    def blank(item: re.Match[str]) -> str:
        return re.sub(r"[^\n]", " ", item[0])

    code = _RUBY_HEREDOC.sub(blank, text)
    code = re.sub(r"^=begin\b.*?^=end\b[^\n]*", blank, code, flags=re.M | re.S)
    return _RUBY_LITERAL.sub(blank, code)


def c_family_views(text: str) -> tuple[str, str]:
    """Keep offsets stable while separating code from supported literal spans."""
    code = list(text)
    quotes = list(text)
    for token in _C_LITERALS.finditer(text):
        blank = re.sub(r"[^\n]", " ", token[0])
        code[token.start() : token.end()] = blank
        if token["comment"] is not None:
            quotes[token.start() : token.end()] = blank
    return "".join(code), "".join(quotes)


def go_imports(code: str, quoted: str) -> Iterator[tuple[str, int]]:
    for spec in _GO_SINGLE.finditer(quoted):
        if code[spec.start() : spec.start(1)].strip():
            yield spec[1], quoted.count("\n", 0, spec.start(1)) + 1
    for block in _GO_BLOCK.finditer(quoted):
        if not code[block.start() : block.start(1)].strip():
            continue
        for spec in _GO_SPEC.finditer(block[1]):
            offset = block.start(1) + spec.start(1)
            yield spec[1], quoted.count("\n", 0, offset) + 1


def native_imports(path: str, code: str, quoted: str) -> Iterator[tuple[str, tuple[str, ...], int]]:
    """Yield literal local native dependencies, with candidates relative to the file."""
    if path.endswith(".rs"):
        stem = splitext(path.rsplit("/", 1)[-1])[0]
        root = "" if stem in {"lib", "main", "mod"} else stem + "/"
        for item in _RUST_MOD.finditer(code):
            name = root + item[1]
            yield name, (".rs", "/mod.rs"), code.count("\n", 0, item.start(1)) + 1
    else:
        for item in _CPP_INCLUDE.finditer(quoted):
            if code[item.start() : item.start(1)].strip():
                yield item[1], ("",), quoted.count("\n", 0, item.start(1)) + 1


class HtmlAssets(HTMLParser):
    """Collect literal local resource URLs without resolving or fetching them."""

    def __init__(self, path: str) -> None:
        super().__init__(convert_charrefs=True)
        self.path = path
        self.references: list[tuple[str, int]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = {"link": "href", "img": "src", "script": "src", "source": "src"}.get(tag)
        for key, value in attrs:
            if key != attr or not value or value.startswith("//") or "{" in value:
                continue
            url = urlsplit(value)
            if not url.scheme and not url.netloc and url.path:
                target = (
                    normpath(join(dirname(self.path), url.path))
                    if not url.path.startswith("/")
                    else normpath(url.path.lstrip("/"))
                )
                if target != ".." and not target.startswith("../"):
                    self.references.append((target, self.getpos()[0]))
