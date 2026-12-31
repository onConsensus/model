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


def native_imports(path: str, text: str) -> Iterator[tuple[str, tuple[str, ...], int]]:
    """Yield literal local native dependencies, with candidates relative to the file."""
    if path.endswith(".rs"):
        stem = splitext(path.rsplit("/", 1)[-1])[0]
        root = "" if stem in {"lib", "main", "mod"} else stem + "/"
        for item in _RUST_MOD.finditer(text):
            name = root + item[1]
            yield name, (".rs", "/mod.rs"), text.count("\n", 0, item.start(1)) + 1
    else:
        for item in _CPP_INCLUDE.finditer(text):
            yield item[1], ("",), text.count("\n", 0, item.start(1)) + 1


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
