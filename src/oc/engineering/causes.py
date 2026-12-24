"""Families of failure: how each shows in a log, where its cause can be, and a
regression test that fails until the cause is fixed.

A finder gets the log match and returns places in the source that explain it. It
reads the repository only, so the text of a log can point but never instruct.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from fnmatch import fnmatchcase

from oc.engineering.impact import Graph
from oc.engineering.scan import front_matter, line_at

Changed = Mapping[str, tuple[int, int] | None]


@dataclass(frozen=True, slots=True)
class Place:
    path: str
    start: int
    end: int
    why: str
    test: str | None = None


@dataclass(frozen=True, slots=True)
class Context:
    graph: Graph
    changed: Changed
    log: str
    texts: dict[str, str] = field(default_factory=dict)

    def text(self, path: str) -> str:
        if path not in self.texts:
            data = self.graph.index.read(path) if path in self.graph.kinds else b""
            self.texts[path] = data.decode("utf-8", "replace")
        return self.texts[path]

    def span(self, path: str) -> tuple[int, int]:
        """The changed lines, or the whole file when the record does not give them."""
        return self.changed.get(path) or (1, max(1, len(self.text(path).splitlines())))

    def of_kind(self, *kinds: str) -> list[str]:
        return sorted(path for path, kind in self.graph.kinds.items() if kind in kinds)


Finder = Callable[[Context, re.Match[str]], Iterator[Place]]


@dataclass(frozen=True, slots=True)
class Family:
    name: str
    symptom: re.Pattern[str]
    find: Finder
    visual: bool = False


def _test(name: str, body: str, **values: object) -> str:
    """A standalone unittest module. Values are JSON literals, never spliced code."""
    lines = [f"{key.upper()} = {json.dumps(value)}" for key, value in values.items()]
    return (
        "import re\nimport unittest\nfrom pathlib import Path\n\n"
        + "\n".join(lines)
        + f"\n\n\nclass Regression(unittest.TestCase):\n    def test_{name}(self):\n"
        + "".join(f"        {line}\n" if line else "\n" for line in body.strip("\n").split("\n"))
        + '\n\nif __name__ == "__main__":\n    unittest.main()\n'
    )


def _include(context: Context, match: re.Match[str]) -> Iterator[Place]:
    target = "_includes/" + match["name"]
    for edge in context.graph.users(target):
        if edge.relation == "includes" and context.graph.missing(edge):
            test = _test(
                "includes_exist",
                r"""
text = Path(PAGE).read_text(encoding="utf-8")
for name in re.findall(r"\{%-?\s*include\s+([\w./-]+)", text):
    self.assertTrue(Path("_includes", name).is_file(), name)
""",
                page=edge.source,
            )
            yield Place(edge.source, edge.line, edge.line, f"includes {target}, which is missing",
                        test)  # fmt: skip


def _join(context: Context, match: re.Match[str]) -> Iterator[Place]:
    """A front matter value without an entry in the data file of the same name."""
    value = match["value"]
    for page in context.of_kind("page", "draft"):
        if page not in context.log:
            continue
        front = front_matter(context.text(page))
        for key, node in (front.mapping() if front else {}).items():
            for item in node.nodes():
                if item.text() != value:
                    continue
                for data in (f"_data/{key}.yml", f"_data/{key}s.yml"):
                    pattern = rf"^{re.escape(value)}\s*:"
                    if data not in context.graph.kinds or re.search(
                        pattern, context.text(data), re.M
                    ):
                        continue
                    test = _test(
                        "value_has_an_entry",
                        r"""
page, data = (Path(p).read_text(encoding="utf-8") for p in (PAGE, DATA))
used = re.search(rf"^{KEY}\s*:\s*['\"]?([\w.-]+)", page, re.M)[1]
self.assertRegex(data, rf"(?m)^{re.escape(used)}\s*:")
""",
                        page=page, data=data, key=key,
                    )  # fmt: skip
                    yield Place(page, item.line, item.line, f"names an entry {data} lacks", test)
                    if data in context.changed:
                        yield Place(data, *context.span(data),
                                    f"changed, and lacks an entry {page} names", test)  # fmt: skip


def _study(context: Context, match: re.Match[str]) -> Iterator[Place]:
    folder = f"methodology/{match['study']}/"
    result = folder + "result.json"
    for path in context.changed:
        if not path.startswith(folder) or path == result or path not in context.graph.kinds:
            continue
        name, test = path.removeprefix(folder), None
        if f'"{name}"' in context.text(result):
            test = _test(
                "result_names_its_inputs",
                """
import hashlib
import json

inputs = json.loads(Path(RESULT).read_text(encoding="utf-8"))["inputs"]
for name, digest in inputs.items():
    data = (Path(RESULT).parent / name).read_bytes()
    self.assertEqual(hashlib.sha256(data).hexdigest(), digest, name)
""",
                result=result,
            )
        yield Place(path, *context.span(path), f"changed, but {result} records the old run", test)


def _lane(context: Context, match: re.Match[str]) -> Iterator[Place]:
    path = match["path"]
    for script in context.of_kind("script"):
        text = context.text(script)
        if "lane" not in text.lower():
            continue
        for literal in re.finditer(r"""(['"])([^'"\n]*[*/][^'"\n]*)\1""", text):
            if not fnmatchcase(path, literal[2]):
                continue
            line, test = line_at(text, literal.start()), None
            if script.endswith(".py") and re.search(r"^def classify\(", text, re.M):
                test = _test(
                    "path_is_in_its_lane",
                    """
import importlib.util

spec = importlib.util.spec_from_file_location("router", ROUTER)
router = importlib.util.module_from_spec(spec)
spec.loader.exec_module(router)
self.assertIn(LANE, router.classify(CHANGED)[0])
""",
                    router=script, changed=path, lane=match["lane"],
                )  # fmt: skip
            yield Place(script, line, line, f"this rule decides the lane of {path}", test)


_WIDTH = r"(?:^|[\s;{])(?:min-)?width\s*:\s*(\d+)px\s*[;}]"


def _width(context: Context, match: re.Match[str]) -> Iterator[Place]:
    limit = int(match["limit"])
    for path in context.of_kind("style"):
        text = context.text(path)
        for found in re.finditer(_WIDTH, text):
            if int(found[1]) <= limit:
                continue
            line = line_at(text, found.start(1))
            test = _test(
                "no_fixed_width_beyond_the_viewport",
                """
text = Path(STYLE).read_text(encoding="utf-8")
wide = [int(w) for w in re.findall(WIDTH, text) if int(w) > LIMIT]
self.assertEqual(wide, [])
""",
                style=path, width=_WIDTH, limit=limit,
            )  # fmt: skip
            exact = found[1] == match["actual"]
            why = f"fixed at {found[1]}px, wider than the {limit}px viewport"
            yield Place(path, line, line, why + (" and equal to the overflow" if exact else ""),
                        test)  # fmt: skip


def unguarded_body(text: str) -> int | None:
    """The line where a layout prints the body outside any embargo condition."""
    open_blocks: list[bool] = []
    for tag in re.finditer(
        r"\{%-?\s*(if|unless|endif|endunless)\b(.*?)%\}|\{\{-?\s*content\b", text
    ):
        if tag[1] in ("if", "unless"):
            open_blocks.append("embargo" in tag[2])
        elif tag[1]:
            del open_blocks[-1:]
        elif not any(open_blocks):
            return line_at(text, tag.start())
    return None


def _gate(context: Context, match: re.Match[str]) -> Iterator[Place]:
    for edge in context.graph.edges:
        if edge.relation != "layout" or context.graph.kinds.get(edge.source) != "page":
            continue
        slug = edge.source.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        if not slug.endswith(match["slug"]) or edge.target not in context.graph.kinds:
            continue
        line = unguarded_body(context.text(edge.target))
        if line is not None:
            test = _test(
                "body_is_behind_the_embargo",
                r"""
text = Path(LAYOUT).read_text(encoding="utf-8")
guards = []
for tag in re.finditer(r"\{%-?\s*(if|unless|endif|endunless)\b(.*?)%\}|\{\{-?\s*content\b", text):
    if tag[1] in ("if", "unless"):
        guards.append("embargo" in tag[2])
    elif tag[1]:
        guards.pop()
    else:
        self.assertTrue(any(guards), "the body is printed without an embargo condition")
""",
                layout=edge.target,
            )
            yield Place(edge.target, line, line, "prints the body outside the embargo condition",
                        test)  # fmt: skip


FAMILIES = (
    Family("LIQUID_INCLUDE",
           re.compile(r"[Cc]ould not locate the included file '(?P<name>[\w./-]+)'"), _include),
    Family("PUBLICATION_GATE",
           re.compile(r"(?:sealed|withheld|embargoed)\b.*?'(?P<slug>[\w-]+)'", re.I), _gate),
    Family("PREVIEW_WIDTH",
           re.compile(r"scrollWidth (?P<actual>\d+) > clientWidth (?P<limit>\d+)"), _width,
           visual=True),
    Family("CI_LANE",
           re.compile(r"'(?P<path>[\w./-]+)' .*\blanes? .*expected '(?P<lane>\w+)'"), _lane),
    Family("STUDY_CHANGE",
           re.compile(r"methodology/(?P<study>[\w-]+)/\S*:? .*\b(?:expected|differs|mismatch)\b"),
           _study),
    Family("DATA_JOIN",
           re.compile(r"\b(?:unknown|undefined|unresolved|no such)\b.*?'(?P<value>[\w.-]+)'", re.I),
           _join),
)  # fmt: skip
