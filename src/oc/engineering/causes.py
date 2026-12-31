"""Families of failure: how each shows in a log, where its cause can be, and a
regression test that fails until the cause is fixed.

A finder gets the log match and returns places in the source that explain it. It
reads the repository only, so the text of a log can point but never instruct.
"""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from fnmatch import fnmatchcase

from oc.core.canonical import digest_bytes
from oc.core.errors import OcError
from oc.engineering.impact import Graph
from oc.engineering.languages import strict_json
from oc.engineering.scan import front_matter, line_at
from oc.engineering.yamlish import parse

Changed = Mapping[str, tuple[int, int] | None]


@dataclass(frozen=True, slots=True)
class Place:
    path: str
    start: int
    end: int
    why: str
    test: str | None = None
    premises: tuple[tuple[str, int, int], ...] = ()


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
                    if data not in context.graph.kinds:
                        continue
                    try:
                        entries = parse(context.text(data)).mapping()
                    except OcError:
                        continue
                    if value in entries:
                        continue
                    test = _test(
                        "value_has_an_entry",
                        r"""
page, data = (Path(p).read_text(encoding="utf-8") for p in (PAGE, DATA))
used = re.search(rf"^{KEY}\s*:\s*['\"]?([\w.-]+)", page, re.M)[1]
self.assertRegex(data, rf"(?m)^(?:{re.escape(used)}|'{re.escape(used)}'|\"{re.escape(used)}\")\s*:")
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
    try:
        if context.graph.kinds.get(result) != "experiment":
            return
        document = strict_json(context.text(result))
    except (ValueError, RecursionError):
        return
    inputs = document.get("inputs") if isinstance(document, dict) else None
    if not isinstance(inputs, dict):
        return
    for path in context.changed:
        if (
            not path.startswith(folder)
            or path == result
            or context.graph.kinds.get(path) != "experiment"
        ):
            continue
        name = path.removeprefix(folder)
        recorded = inputs.get(name)
        if not isinstance(recorded, str) or not re.fullmatch(r"(?:sha256:)?[0-9a-f]{64}", recorded):
            continue
        if recorded.removeprefix("sha256:") == digest_bytes(context.graph.index.read(path))[7:]:
            continue
        test = _test(
            "result_names_its_input",
            """
import hashlib
import json

recorded = json.loads(Path(RESULT).read_text(encoding="utf-8"))["inputs"][INPUT]
self.assertEqual(hashlib.sha256(Path(SOURCE).read_bytes()).hexdigest(),
                 recorded.removeprefix("sha256:"), INPUT)
""",
            result=result, source=path, input=name,
        )  # fmt: skip
        yield Place(path, *context.span(path), f"its digest differs from the one in {result}", test)


def _lane(context: Context, match: re.Match[str]) -> Iterator[Place]:
    path = match["path"]
    for script in context.of_kind("script"):
        if not script.endswith(".py"):
            continue
        text = context.text(script)
        if "RULES" not in text:
            continue
        candidate = _literal_lane(text, path)
        if candidate is not None:
            line, actual = candidate
            if actual == match["lane"]:
                continue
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
            yield Place(
                script,
                line,
                line,
                f"the first matching rule assigns {actual}, not {match['lane']}",
                test,
            )


def _literal_lane(text: str, path: str) -> tuple[int, str] | None:
    """Interpret the small first-match table shape used by the synthetic lane runner."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return None
    functions = [
        node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "classify"
    ]
    tables = [node.value for node in tree.body if isinstance(node, ast.Assign)
              and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
              and node.targets[0].id == "RULES"]  # fmt: skip
    if len(functions) != 1 or len(tables) != 1 or not isinstance(tables[0], ast.Tuple | ast.List):
        return None
    shape = ast.parse(
        "for pattern, lane in RULES:\n"
        "    if fnmatchcase(path, pattern):\n"
        "        return {lane}, [pattern]\n"
    ).body[0]
    body = functions[0].body
    if not body or ast.dump(body[0]) != ast.dump(shape):
        return None
    for row in tables[0].elts:
        if not isinstance(row, ast.Tuple | ast.List) or len(row.elts) != 2:
            return None
        pattern, lane = row.elts
        if not isinstance(pattern, ast.Constant) or not isinstance(pattern.value, str):
            return None
        if not isinstance(lane, ast.Constant) or not isinstance(lane.value, str):
            return None
        if fnmatchcase(path, pattern.value):
            return row.lineno, lane.value
    return None


_WIDTH = r"(?:^|[\s;{])(?:min-)?width\s*:\s*(\d{1,9})px\s*[;}]"
_STYLE_TEXT = r"""(?s)/\*.*?(?:\*/|$)|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'"""


def _width(context: Context, match: re.Match[str]) -> Iterator[Place]:
    limit = int(match["limit"])
    for path in context.of_kind("style"):
        pattern = _STYLE_TEXT + (r"|(?<!:)//[^\n]*" if path.endswith((".scss", ".sass")) else "")
        text = re.sub(pattern, lambda item: re.sub(r"[^\n]", " ", item[0]), context.text(path))
        for found in re.finditer(_WIDTH, text):
            if int(found[1]) <= limit:
                continue
            line = line_at(text, found.start(1))
            test = _test(
                "no_fixed_width_beyond_the_viewport",
                r"""
text = Path(STYLE).read_text(encoding="utf-8")
live = re.sub(MASK, lambda part: re.sub(r"[^\n]", " ", part[0]), text)
wide = [int(w) for w in re.findall(WIDTH, live) if int(w) > LIMIT]
self.assertEqual(wide, [])
""",
                style=path, width=_WIDTH, limit=limit, mask=pattern,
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


def _static_bindings(tree: ast.Module) -> set[str] | None:
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Import | ast.ImportFrom):
            if any(alias.name == "*" for alias in node.names):
                return None
            names.update(alias.asname or alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.add(node.name)
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(not isinstance(target, ast.Name) for target in targets):
                return None
            names.update(target.id for target in targets if isinstance(target, ast.Name))
        elif not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)):
            return None
    return None if "__getattr__" in names else names


def _python_import(context: Context, match: re.Match[str]) -> Iterator[Place]:
    module, name = match["module"], match["name"]
    stem = module.replace(".", "/")
    provider = [
        candidate
        for root in ("", "src/")
        for candidate in (root + stem + ".py", root + stem + "/__init__.py")
        if candidate in context.graph.kinds
    ]
    if len(provider) != 1:
        return
    target = provider[0]
    try:
        # Keep the provider premise tied to the same LF line convention as locators.
        raw = context.graph.index.read(target)
        parsed = ast.parse(raw)
        exported = _static_bindings(parsed)
        if exported is None or name in exported:
            return
        if target.endswith("/__init__.py") and any(
            path in context.graph.kinds
            for path in (
                target.replace("__init__.py", f"{name}.py"),
                target.replace("__init__.py", f"{name}/__init__.py"),
            )
        ):
            return
        provider_end = max(1, raw.count(b"\n") + int(not raw.endswith(b"\n")))
    except (OcError, SyntaxError, ValueError, RecursionError):
        return
    for edge in context.graph.users(target):
        if edge.relation != "imports" or not edge.resolved or not edge.source.endswith(".py"):
            continue
        try:
            caller = ast.parse(context.graph.index.read(edge.source))
        except (OcError, SyntaxError, ValueError, RecursionError):
            continue
        for node in ast.walk(caller):
            if (
                isinstance(node, ast.ImportFrom)
                and node.level == 0
                and node.module == module
                and node.lineno == edge.line
                and any(alias.name == name for alias in node.names)
            ):
                test = _test(
                    "provider_binds_imported_name",
                    """import ast
tree = ast.parse(Path(PROVIDER).read_bytes())
self.assertTrue(any(
    getattr(node, "name", None) == SYMBOL
    or any(getattr(target, "id", None) == SYMBOL for target in getattr(node, "targets", []))
    or getattr(getattr(node, "target", None), "id", None) == SYMBOL
    or any((alias.asname or alias.name.split(".")[0]) == SYMBOL
           for alias in getattr(node, "names", []))
    for node in tree.body
), "the provider must bind the imported name")""",
                    provider=target,
                    symbol=name,
                )
                yield Place(
                    edge.source,
                    node.lineno,
                    node.end_lineno or node.lineno,
                    "imports a name absent from the pinned provider's static bindings",
                    test,
                    ((target, 1, provider_end),),
                )


FAMILIES = (
    Family("PYTHON_IMPORT",
           re.compile(r"(?m)^[ \t]*ImportError: cannot import name '(?P<name>[A-Za-z_]\w*)' "
                      r"from '(?P<module>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)'"), _python_import),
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
