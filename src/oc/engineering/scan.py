"""What each file of a Jekyll site refers to, found without running anything.

`StaticIndex` implements the core `RepositoryIndex` protocol. It stands in until
the index area (#4) provides one, and consumers use only the protocol.

An edge points from a file to what it depends on. A target ending in `/` means
any file below that directory. `resolved` is False when the text does not settle
the target, as with `{% include {{ name }} %}`. Consumers must treat those as
possible, never as absent. A resolved target that does not exist is a broken
reference.
"""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from posixpath import dirname, join, normpath

from oc.core.errors import OcError
from oc.core.interfaces import Edge, IndexedFile
from oc.core.paths import safe_relpath
from oc.engineering.languages import (
    JS_SUFFIXES,
    NATIVE_SUFFIXES,
    NATIVE_SYMBOLS,
    HtmlAssets,
    c_family_views,
    go_imports,
    native_imports,
    ruby_code,
    strict_json,
)
from oc.engineering.reasons import EngineeringReason as R
from oc.engineering.sources import GitSource, Source
from oc.engineering.workflows import parse_workflow
from oc.engineering.yamlish import Node, parse, strings

# Recorded copies and vendored code are listed but are not live source.
OPAQUE = ("methodology/evidence/", "_third_party/", "node_modules/", "vendor/")
SITE_SUFFIXES = (".html", ".md", ".markdown", ".xml", ".json", ".txt", ".scss", ".css", ".js")
SCRIPT_SUFFIXES = (".py", ".rb", ".go", ".sh", *JS_SUFFIXES, *NATIVE_SUFFIXES)
LANGUAGE_CONFIGS = {
    ".py": ("pyproject.toml", "setup.cfg"),
    ".rb": ("Gemfile",),
    ".go": ("go.mod",),
    **dict.fromkeys(JS_SUFFIXES, ("tsconfig.json", "package.json")),
    **dict.fromkeys(NATIVE_SUFFIXES, ("CMakeLists.txt",)),
    ".rs": ("Cargo.toml",),
}
MAX_TEXT = 2 * 1024 * 1024

_FRONT = re.compile(r"\A---[ \t]*\r?\n(.*?)^---[ \t]*\r?$", re.DOTALL | re.MULTILINE)
_LIQUID_OFF = re.compile(
    r"\{%-?\s*(comment|raw)\s*-?%\}.*?\{%-?\s*end\1\s*-?%\}|<!--.*?-->", re.DOTALL
)
_INCLUDE = re.compile(r"\{%-?\s*(include|include_relative|include_cached)\s+(\{\{.*?\}\}|[^\s%]+)")
_SITE = re.compile(r"\bsite\.(\w+)((?:\.\w+)*)(\[)?")
_SASS = re.compile(r"@(?:import|use|forward)\s+([^;]+);")
_TOKEN = re.compile(r"[A-Za-z0-9_.@*/-]*[A-Za-z0-9_*]")
_WRITES = re.compile(
    r"\.write_(?:text|bytes)\(|File\.write\(|writeFile(?:Sync)?\(|"
    r"open\([^)\n]*['\"][wa]b?['\"]|os\.replace\("
)
_JS_IMPORT = re.compile(r"""(?:\brequire\(|\bimport\(|\bfrom|\bimport)\s*(['"`])([^'"`\n]+)\1""")
_JS_DYNAMIC = re.compile(r"\b(?:require|import)\(\s*[^'\"`\s)]")
_RUBY_IMPORT = re.compile(r"""^\s*(?:require_relative|load)\s*\(?\s*(['"])([^'"\n]+)\1""", re.M)
_RUBY_DYNAMIC = re.compile(r"^\s*(?:require_relative|load)\s*\(?\s*[^'\"\s(]", re.M)
_LITERAL = re.compile(r"""'([^'\n]*)'|"([^"\n]*)"|`([^`]*)`""")
_SYMBOLS = {
    ".rb": re.compile(r"^\s*(def|class|module)\s+((?:self\.)?[\w:]+[?!=]?)", re.M),
    ".js": re.compile(
        r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(function|class|const)\s*\*?\s+(\w+)"
        r"(?=\s*(?:\(|\{|extends\b|=\s*(?:async\s*)?(?:\(|function\b|\w+\s*=>)))",
        re.M,
    ),
    ".go": re.compile(r"^(func|type)\s+(?:\([^)]*\)\s*)?(\w+)", re.M),
}
for _js in JS_SUFFIXES:
    _SYMBOLS[_js] = _SYMBOLS[".js"]
for _ts in (".ts", ".tsx", ".mts"):
    _SYMBOLS[_ts] = re.compile(
        r"^[ \t]*(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:async\s+)?"
        r"(function|class|const|interface|type|enum)\s*\*?\s+(\w+)",
        re.M,
    )
for _native in NATIVE_SUFFIXES:
    _SYMBOLS[_native] = NATIVE_SYMBOLS.get(_native, NATIVE_SYMBOLS["cpp"])


@dataclass(frozen=True, slots=True)
class Symbol:
    """`end_line` is known only where a real parser exists, which is Python."""

    path: str
    name: str
    kind: str
    line: int
    end_line: int | None = None


@dataclass(frozen=True, slots=True)
class Config:
    collections: frozenset[str] = frozenset({"posts"})
    exclude: tuple[str, ...] = ()
    include: tuple[str, ...] = ()
    defaults: tuple[tuple[str, str, str, int], ...] = ()  # path, type, layout, line


def suffix(path: str) -> str:
    name = path.rsplit("/", 1)[-1]
    return "." + name.rsplit(".", 1)[1].lower() if "." in name else ""


def front_matter(text: str) -> Node | None:
    """None without front matter. An empty block is an empty mapping."""
    match = _FRONT.match(text)
    if match is None:
        return None
    node = parse(match[1], first_line=2)
    return node if isinstance(node.value, dict) else Node({}, 1)


def line_at(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _blank(pattern: re.Pattern[str], text: str) -> str:
    """Remove matches but keep every line number."""
    return pattern.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), text)


def read_config(text: str) -> Config:
    root = parse(text)
    defaults = []
    for item in (root.get("defaults") or Node([], 1)).nodes():
        layout = item.get("values", "layout")
        if layout and layout.text():
            scope = [item.get("scope", key) for key in ("path", "type")]
            path, kind = ((node.text() if node else None) or "" for node in scope)
            defaults.append((path, kind, layout.text() or "", layout.line))
    declared = root.get("collections")
    names = declared.mapping() if declared else {}
    return Config(
        frozenset({"posts", *names, *strings(declared)}),
        strings(root.get("exclude")),
        strings(root.get("include")),
        tuple(defaults),
    )


class StaticIndex:
    """All files, edges and symbols of one revision."""

    def __init__(self, source: Source) -> None:
        self.source = source
        self.revision = source.revision
        self.unscanned: dict[str, str] = dict.fromkeys(source.skipped, R.ENGINEERING_NOT_SCANNED)
        self._names = source.files
        self._dirs = {d for path in source.files for d in _parents(path)}
        self._inside: dict[str, list[str]] = {}
        for path in source.files:
            self._inside.setdefault(dirname(path), []).append(path)
        self._edges: set[Edge] = set()
        self._symbols: list[Symbol] = []
        texts = self._texts()
        self.config = Config()
        if "_config.yml" in texts:
            self.config = (
                self._attempt("_config.yml", read_config, texts["_config.yml"]) or Config()
            )
        self._front = {
            path: front
            for path, text in texts.items()
            if text.startswith("---")
            and suffix(path) in SITE_SUFFIXES
            and (front := self._attempt(path, front_matter, text)) is not None
        }
        self._modules = _go_modules(texts)
        self._kinds = {path: self._classify(path) for path in source.files}
        for path, text in texts.items():
            self._attempt(path, self._scan, path, text)

    # The RepositoryIndex protocol.

    def files(self) -> Sequence[IndexedFile]:
        return [IndexedFile(p, d, self._kinds[p]) for p, d in sorted(self._names.items())]

    def edges(self) -> Sequence[Edge]:
        return sorted(self._edges, key=lambda e: (e.source, e.line, e.target, e.relation))

    def read(self, path: str) -> bytes:
        return self.source.read(path)

    # Beyond the protocol.

    def symbols(self) -> Sequence[Symbol]:
        return sorted(self._symbols, key=lambda s: (s.path, s.line, s.name))

    def _attempt[**P, T](
        self, path: str, work: Callable[P, T], /, *args: P.args, **options: P.kwargs
    ) -> T | None:
        """A file that cannot be read safely is reported, never silently ignored."""
        try:
            return work(*args, **options)
        except OcError as error:
            self.unscanned[path] = str(error.code)
        except (SyntaxError, ValueError, RecursionError):
            self.unscanned[path] = R.ENGINEERING_NOT_SCANNED
        return None

    def _texts(self) -> dict[str, str]:
        wanted = [
            path
            for path in sorted(self._names)
            if not path.startswith(OPAQUE)
            and suffix(path) in {*SITE_SUFFIXES, *SCRIPT_SUFFIXES, ".yml", ".yaml", ".mod", ""}
        ]
        if isinstance(self.source, GitSource):
            self.source.load(wanted)
        texts = {}
        for path in wanted:
            data = self._attempt(path, self.source.read, path)
            if data is None:
                continue
            if len(data) > MAX_TEXT:
                self.unscanned[path] = R.ENGINEERING_NOT_SCANNED
                continue
            text = self._attempt(path, bytes.decode, data)
            if text is not None:
                texts[path] = text.replace("\r\n", "\n")
        return texts

    def _classify(self, path: str) -> str:
        top, name, end = path.split("/", 1)[0], path.rsplit("/", 1)[-1], suffix(path)
        if path.startswith(OPAQUE):
            return "evidence" if path.startswith(OPAQUE[0]) else "vendored"
        if path.startswith(".github/workflows/") and end in (".yml", ".yaml"):
            return "workflow"
        if path == "_config.yml":
            return "config"
        if (
            top == "tests"
            or (end in SCRIPT_SUFFIXES and re.match(r"(?:test_.+|.+(?:_test|\.test)\.\w+$)", name))
        ):  # fmt: skip
            return "test"
        for prefix, kind in (
            ("_layouts", "template"), ("_includes", "template"), ("_data", "data"),
            ("_sass", "style"), ("_drafts", "draft"),
        ):  # fmt: skip
            if top == prefix:
                return kind
        if self._is_page(path):
            return "style" if end in (".scss", ".css") else "page"
        if top == "methodology":
            return "experiment"
        if end in (".scss", ".css"):
            return "style"
        if end in SCRIPT_SUFFIXES or path.startswith((".github/actions/", ".github/ci-tools/")):
            return "script"
        return "document" if end in (".md", ".markdown") else "other"

    def _is_page(self, path: str) -> bool:
        if path not in self._front or path in self.unscanned:
            return False
        if any(path == x or fnmatchcase(path, x) or path.startswith(x.rstrip("/") + "/")
               for x in self.config.exclude):  # fmt: skip
            return False
        first, *rest = path.split("/")[:-1] or [""]
        if first.startswith("_") and first[1:] not in self.config.collections:
            return False
        hidden = [part for part in (*rest, *([] if first.startswith("_") else [first]))
                  if part[:1] in "._#~" and part and part not in self.config.include]  # fmt: skip
        return not hidden

    def _add(self, source: str, target: str, relation: str, line: int, sure: bool = True) -> None:
        if source != target:
            self._edges.add(Edge(source, target, relation, line, sure))

    def _scan(self, path: str, text: str) -> None:
        kind, end = self._kinds[path], suffix(path)
        if kind == "workflow":
            self._workflow(path, text)
            return
        if kind == "config":
            return
        if kind == "experiment" and path.endswith("/result.json"):
            self._study_inputs(path, text)
        if end in LANGUAGE_CONFIGS:
            self._language_configs(path, end)
        if path in self._front:
            self._page(path, kind)
        if kind in ("page", "template", "draft") or (kind == "style" and path in self._front):
            self._liquid(path, text)
        if end in (".scss", ".css"):
            self._sass(path, text)
        elif end == ".html" and kind == "other":
            assets = HtmlAssets(path)
            assets.feed(text)
            for target, line in assets.references:
                self._add(path, target, "asset", line)
        elif end == ".py":
            self._python(path, text)
        elif end in SCRIPT_SUFFIXES and kind != "page":
            self._script(path, text)
        elif kind == "document":
            self._mentions(path, text, "documents")

    def _language_configs(self, path: str, end: str) -> None:
        parent = dirname(path)
        for folder in dict.fromkeys((parent, *_parents(parent), "")):
            for name in LANGUAGE_CONFIGS[end]:
                target = join(folder, name)
                if target in self._names:
                    self._add(path, target, "config", 1)

    def _study_inputs(self, path: str, text: str) -> None:
        document = strict_json(text)
        inputs = document.get("inputs") if isinstance(document, dict) else None
        if not isinstance(inputs, dict):
            return
        for name, digest in inputs.items():
            if not isinstance(digest, str) or not re.fullmatch(r"(?:sha256:)?[0-9a-f]{64}", digest):
                continue
            target = join(dirname(path), safe_relpath(name).as_posix())
            member = re.search(
                rf"{re.escape(json.dumps(name))}\s*:\s*{re.escape(json.dumps(digest))}", text
            )
            self._add(path, target, "study_input", line_at(text, member.start()) if member else 1)

    # Pages, templates and styles.

    def _page(self, path: str, kind: str) -> None:
        front = self._front[path]
        layout = front.get("layout")
        if layout and layout.text() not in (None, "null", "none", "nil", "false"):
            self._layout(path, layout.text() or "", path, layout.line)
        if kind != "page":
            return
        self._add(path, "_config.yml", "config", 1)
        first = path.split("/", 1)[0]
        collection = first[1:] if first.startswith("_") else "pages"
        chosen: tuple[int, str, int] | None = None
        for scope, wanted, name, line in self.config.defaults:
            inside = not scope or path == scope or path.startswith(scope.rstrip("/") + "/")
            weight = len(scope) * 2 + bool(wanted)
            if inside and wanted in ("", collection) and (chosen is None or weight >= chosen[0]):
                chosen = (weight, name, line)
        if layout is None and chosen:
            self._layout(path, chosen[1], "_config.yml", chosen[2])
        for key, node in front.mapping().items():
            for name in (key, key + "s"):
                if name not in self.config.collections or name == collection:
                    continue
                for value in node.nodes():
                    if (slug := value.text()) and re.fullmatch(r"[\w.-]+", slug):
                        self._add(path, f"_{name}/{slug}.md", "member", value.line)

    def _layout(self, path: str, name: str, stated_in: str, line: int) -> None:
        """A layout set by a default is stated in _config.yml, which gets its own edge."""
        found = [f for f in self._inside.get("_layouts", []) if f.startswith(f"_layouts/{name}.")]
        for target in found or [f"_layouts/{name}.html"]:
            self._add(path, target, "layout", line if stated_in == path else 1)

    def _liquid(self, path: str, text: str) -> None:
        live = _blank(_LIQUID_OFF, text)
        for match in _INCLUDE.finditer(live):
            line, name = line_at(live, match.start()), match[2].strip("'\"")
            base = dirname(path) if match[1] == "include_relative" else "_includes"
            if "{{" in name:
                self._add(path, base + "/", "includes", line, False)
            else:
                self._add(path, normpath(join(base, name)), "includes", line)
        for tag in re.finditer(r"\{%.*?%\}|\{\{.*?\}\}", live, re.DOTALL):
            for match in _SITE.finditer(tag[0]):
                line = line_at(live, tag.start() + match.start())
                if match[1] == "data":
                    self._data(path, match[2], bool(match[3]), line)
                elif match[1] in self.config.collections:
                    self._add(path, f"_{match[1]}/", "lists", line)
        for match in re.finditer(r"""["'(]/?((?:assets|js|images|scripts)/[^"'()\s{}?#]+)""", live):
            built = re.sub(r"\.css$", ".scss", match[1])
            for target in {match[1], built} & self._names.keys():
                self._add(path, target, "asset", line_at(live, match.start()))

    def _data(self, path: str, members: str, indexed: bool, line: int) -> None:
        base = "_data"
        for name in members.split(".")[1:]:
            wanted = {f"{base}/{name}.{end}" for end in ("yml", "yaml", "json", "csv")}
            found = sorted(wanted & self._names.keys())
            for target in found:
                self._add(path, target, "data", line)
            if found:
                return
            if f"{base}/{name}" not in self._dirs:
                if name not in ("size", "first", "last"):
                    self._add(path, f"{base}/{name}.yml", "data", line)
                return
            base = f"{base}/{name}"
        self._add(path, base + "/", "data", line, not indexed)

    def _sass(self, path: str, text: str) -> None:
        live = _blank(re.compile(r"/\*.*?\*/|(?<!:)//[^\n]*", re.DOTALL), text)
        for match in _SASS.finditer(live):
            line = line_at(live, match.start())
            for part in re.findall(r"""(?:^|,)\s*['"]([^'"]+)['"]""", match[1]):
                if part.startswith(("http:", "https:", "//")):
                    continue
                if part.endswith(".css"):
                    self._add(path, normpath(join(dirname(path), part)), "imports", line)
                    continue
                folder, _, name = part.rpartition("/")
                places = [
                    normpath(join(base, folder, prefix + name + end))
                    for base in (dirname(path), "_sass")
                    for prefix in ("_", "")
                    for end in ("", ".scss", ".sass")
                ]
                found = [place for place in places if place in self._names]
                missing = normpath(join("_sass", folder, f"_{name}.scss"))
                self._add(path, (found or [missing])[0], "imports", line)
        for match in re.finditer(r"url\(\s*['\"]?([^'\")\s]+)", live):
            target = normpath(join(dirname(path), match[1])).lstrip("/")
            if target in self._names:
                self._add(path, target, "asset", line_at(live, match.start()))

    # Scripts, tests and documents.

    def _python(self, path: str, text: str) -> None:
        tree, here = ast.parse(text), dirname(path)
        plain = set[int]()
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                kind = "class" if isinstance(node, ast.ClassDef) else "function"
                self._symbols.append(Symbol(path, node.name, kind, node.lineno, node.end_lineno))
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
                plain.add(id(node.value))  # a docstring is not a dependency
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                stem = "." * node.level + (node.module or "")
                dot = "" if stem.endswith(".") else "."
                names = [stem, *(f"{stem}{dot}{alias.name}" for alias in node.names)]
            for name in names:
                self._module(path, name, node.lineno)  # type: ignore[attr-defined]
            if isinstance(node, ast.Call):
                self._loader(path, node)
            if isinstance(node, ast.BinOp) and (joined := _joined(node)):
                self._mention(path, joined, self._relation(path), node.lineno, here)
        writes = bool(_WRITES.search(text))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in plain
                and len(node.value) < 4096
            ):
                for token in _TOKEN.findall(node.value):
                    self._mention(path, token, self._relation(path), node.lineno, here, writes)

    def _module(self, path: str, name: str, line: int) -> None:
        level = len(name) - len(name.lstrip("."))
        parts = name.lstrip(".").replace(".", "/")
        base = dirname(path)
        for _ in range(level - 1):
            base = dirname(base)
        for root in [base] if level else [base, "", "src"]:
            for target in (join(root, parts) + ".py", join(root, parts, "__init__.py")):
                if parts and target in self._names:
                    self._add(path, target, "imports", line)
                    return

    def _loader(self, path: str, node: ast.Call) -> None:
        name = node.func.attr if isinstance(node.func, ast.Attribute) else ""
        if name in ("import_module", "spec_from_file_location", "run_path", "run_module") and any(
            not isinstance(argument, ast.Constant) for argument in node.args
        ):
            self._add(path, (dirname(path) or ".") + "/", "imports", node.lineno, False)

    def _script(self, path: str, text: str) -> None:
        end, here = suffix(path), dirname(path)
        if end in (*JS_SUFFIXES, *NATIVE_SUFFIXES, ".go"):
            code, live = c_family_views(text)
        else:
            live = _blank(re.compile(r"^[ \t]*#[^\n]*", re.M), text)
            code = ruby_code(text) if end == ".rb" else live
        if end in _SYMBOLS:
            for match in _SYMBOLS[end].finditer(code):
                line = line_at(code, match.start(2))
                self._symbols.append(Symbol(path, match[2], match[1], line))
        if end in JS_SUFFIXES:
            for match in _JS_IMPORT.finditer(live):
                if match[2].startswith(".") and code[match.start() : match.start(2)].strip():
                    self._import(
                        path,
                        match[2],
                        (".js", ".mjs", ".ts", ".tsx", ".json", "/index.js", "/index.ts"),
                        line_at(live, match.start()),
                    )
            for match in _JS_DYNAMIC.finditer(live):
                if code[match.start() : match.end()].strip():
                    line = line_at(live, match.start())
                    self._add(path, (here or ".") + "/", "imports", line, False)
        elif end == ".rb":
            for match in _RUBY_IMPORT.finditer(live):
                if code[match.start() : match.start(2)].strip():
                    self._import(path, match[2], (".rb",), line_at(live, match.start(2)))
            for match in _RUBY_DYNAMIC.finditer(live):
                if code[match.start() : match.end()].strip():
                    line = line_at(live, match.end())
                    self._add(path, (here or ".") + "/", "imports", line, False)
        elif end in NATIVE_SUFFIXES:
            for name, candidates, line in native_imports(path, code, live):
                self._import(path, name, candidates, line)
        elif end == ".go":
            for imported, line in go_imports(code, live):
                for folder, module in self._modules:
                    if (imported + "/").startswith(module + "/"):
                        target = normpath(join(folder, imported[len(module) :].lstrip("/")))
                        self._add(path, target + "/", "imports", line)
        writes = bool(_WRITES.search(live))
        if end == ".sh":
            self._mentions(path, live, self._relation(path), writes)
            return
        for match in _LITERAL.finditer(live):
            value = match[1] or match[2] or match[3] or ""
            for token in _TOKEN.findall(value):
                line = line_at(live, match.start())
                self._mention(path, token, self._relation(path), line, here, writes)

    def _import(self, path: str, name: str, ends: tuple[str, ...], line: int) -> None:
        target = normpath(join(dirname(path), name))
        if target == ".." or target.startswith(("../", "/")):
            return
        found = [target + end for end in ("", *ends) if target + end in self._names]
        self._add(path, (found or [target + ends[0] if not suffix(target) else target])[0],
                  "imports", line)  # fmt: skip

    def _relation(self, path: str) -> str:
        return "tests" if self._kinds[path] == "test" else "mentions"

    def _mentions(self, path: str, text: str, relation: str, writes: bool = False) -> None:
        for number, line in enumerate(text.split("\n"), 1):
            for token in _TOKEN.findall(line):
                self._mention(path, token, relation, number, dirname(path), writes)

    def _mention(
        self, path: str, token: str, relation: str, line: int, here: str, writes: bool = False
    ) -> None:
        """An exact file name in the text. A glob becomes a possible directory."""
        if "*" in token:
            folder = token.split("*", 1)[0].rpartition("/")[0]
            if folder in self._dirs and relation != "documents":
                self._add(path, folder + "/", relation, line, False)
            return
        if f"methodology/{token}" in self._dirs and relation != "documents":
            # Runners list studies by directory name and build the path at run time.
            self._add(path, f"methodology/{token}/", relation, line, False)
            return
        if "/" not in token and "." not in token:
            return
        for target in (normpath(token.lstrip("/")), normpath(join(here, token))):
            if target in self._names:
                self._add(path, target, relation, line)
                if writes and relation != "tests" and self._kinds[target] in ("data", "page"):
                    # The script may produce this file. Text alone cannot settle it.
                    self._add(target, path, "written_by", 1, False)
                return

    # Workflows.

    def _workflow(self, path: str, text: str) -> None:
        workflow = parse_workflow(path, text)
        for job in workflow.jobs:
            if job.reusable.startswith("./"):
                self._add(path, normpath(job.reusable), "runs", job.line)
            for step in job.steps:
                if step.uses.startswith("./"):
                    self._add(path, normpath(step.uses) + "/", "runs", step.line)
                for offset, line in enumerate(step.run.split("\n")):
                    for target, sure in self._command(line, step.directory):
                        self._add(path, target, "runs", step.run_line + offset, sure)

    def _command(self, line: str, folder: str) -> Iterator[tuple[str, bool]]:
        if line.lstrip().startswith("#"):
            return
        discover = re.search(
            r"unittest discover\b.*?-s\s+(\S+)(?:.*?-p\s+['\"]?([^'\"\s]+))?", line
        )
        if discover:
            base = normpath(join(folder, discover[1]))
            pattern = discover[2] or "test*.py"
            for name in self._names:
                if name.startswith(base + "/") and fnmatchcase(name.rsplit("/", 1)[1], pattern):
                    yield name, True
        for token in _TOKEN.findall(line):
            places = [normpath(join(folder, token)), normpath(token.lstrip("/"))]
            if "unittest" in line:
                places.append(normpath(join(folder, token.split(".")[0] + ".py")))
            if "*" in token:
                base = normpath(join(folder, token.split("*", 1)[0].rpartition("/")[0] or "."))
                if base in self._dirs:
                    yield base + "/", False
                continue
            for place in places:
                if place in self._names:
                    yield place, True
                    break
        if re.search(r"\bjekyll build\b", line):
            yield "_config.yml", True
        if re.search(r"\bgo (?:test|run|vet|build)\b", line) and folder in self._dirs:
            yield folder + "/", True


def _parents(path: str) -> Iterator[str]:
    while path := dirname(path):
        yield path


def _go_modules(texts: dict[str, str]) -> tuple[tuple[str, str], ...]:
    found = []
    for path, text in texts.items():
        if path.rsplit("/", 1)[-1] == "go.mod" and (
            match := re.search(r"^module\s+(\S+)", text, re.M)
        ):
            found.append((dirname(path) or ".", match[1]))
    return tuple(found)


def _joined(node: ast.BinOp) -> str:
    """The constant tail of `ROOT / 'a' / 'b.json'`."""
    parts: list[str] = []
    current: ast.expr = node
    while isinstance(current, ast.BinOp) and isinstance(current.op, ast.Div):
        if not (isinstance(current.right, ast.Constant) and isinstance(current.right.value, str)):
            return ""
        parts.insert(0, current.right.value)
        current = current.left
    return "/".join(parts) if len(parts) > 1 else ""


def reaches(edge: Edge, path: str) -> bool:
    if edge.target.endswith("/"):
        return edge.target == "./" or path.startswith(edge.target)
    return edge.target == path
