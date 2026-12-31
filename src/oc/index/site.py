"""The site as a graph: pages, their addresses and everything they are made from.

`SiteIndex` implements the core `RepositoryIndex` protocol with the edge
conventions of `oc.engineering.scan`: a target ending in `/` means any file below
it, and `resolved` is False when the text alone does not settle the target.

Nothing is rendered. Liquid is not evaluated and no plugin runs, so what depends
on a condition is reported as a possibility.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from posixpath import dirname, join, normpath, splitext
from typing import Any

from oc.core.canonical import digest_bytes, digest_object
from oc.core.contracts import Locator
from oc.core.errors import OcError, Reason
from oc.core.interfaces import Edge, IndexedFile
from oc.core.paths import MAX_SOURCE_BYTES, line_span, safe_relpath
from oc.engineering.reasons import EngineeringReason
from oc.engineering.scan import suffix
from oc.engineering.yamlish import Node, parse, strings
from oc.index.facts import ARCHIVES, MAX_TEXT, Fact, Facts, read_facts, reader_for
from oc.index.reasons import IndexReason as R
from oc.index.science import link_science
from oc.index.tree import SUBMODULE, Tree

_EMPTY = Facts()
_HTML = (".html", ".md", ".markdown")
_NO_LAYOUT = ("null", "none", "nil", "false", "~", "")
_TRUE = frozenset({"true", "yes", "on"})
_FALSE = frozenset({"false", "no", "off"})
_NOT_PUBLIC = frozenset({"draft", "collection", "unpublished", "publication_unknown"})
# Front matter that names a record in a collection.
_MEMBERS = {"author": "authors", "annotator": "authors", "curator": "authors",
            "editor": "authors", "series": "series"}  # fmt: skip
# jekyll-optional-front-matter leaves these names alone; jekyll-readme-index may use READMEs.
_NEVER_PAGES = frozenset("README LICENSE LICENCE COPYING CODE_OF_CONDUCT CONTRIBUTING "
                         "ISSUE_TEMPLATE PULL_REQUEST_TEMPLATE".split())  # fmt: skip
_AXES = {"author": "authors", "series": "series", "list": "lists"}


@dataclass(frozen=True, slots=True)
class Reference:
    """`source` depends on `target`. `key` names the entry inside a data file."""

    source: str
    target: str
    relation: str
    line: int
    resolved: bool = True
    key: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in self.__slots__}


@dataclass(frozen=True, slots=True)
class Page:
    """`basis` says where the address comes from; `basis_line` is in that file.

    `held` lists why a build may leave the page out: a draft, `published: false`,
    a future date or an embargo. Only a build at a known time settles the last two.
    """

    path: str
    url: str | None
    basis: str
    basis_line: int
    collection: str
    slug: str
    aliases: tuple[str, ...] = ()
    held: tuple[tuple[str, str], ...] = ()

    def visible(self, as_of: str) -> bool:
        """Whether nothing in the tree holds the page back at that time."""
        try:
            now = dt.datetime.fromisoformat(as_of)
        except ValueError:
            return False
        if now.tzinfo is None:
            return False
        for reason, value in self.held:
            if reason not in ("date", "embargo"):
                return False
            try:
                start = dt.datetime.fromisoformat(re.sub(r" ([+-]\d{4})$", r"\1", value))
            except ValueError:
                return False
            if (start if start.tzinfo else start.replace(tzinfo=dt.UTC)) > now:
                return False
        return True

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "url": self.url,
            "url_basis": self.basis,
            "url_line": self.basis_line,
            "collection": self.collection,
            "slug": self.slug,
            "aliases": list(self.aliases),
            "held": [{"reason": reason, "value": value} for reason, value in self.held],
        }


@dataclass(frozen=True, slots=True)
class Default:
    path: str
    kind: str
    values: dict[str, tuple[str, int]]


@dataclass(frozen=True, slots=True)
class Config:
    collections: dict[str, tuple[str | None, bool, int]]  # permalink, output, line
    permalink: tuple[str, int]
    exclude: tuple[str, ...]
    include: tuple[str, ...]
    defaults: tuple[Default, ...]


def read_config(text: str) -> Config:
    root = parse(text)
    if root.value is not None and not isinstance(root.value, dict):
        raise OcError(Reason.SCHEMA_INVALID, "the site configuration is not a mapping")
    collections: dict[str, tuple[str | None, bool, int]] = {"posts": (None, True, 1)}
    declared = root.get("collections") or Node(None, 1)
    if isinstance(declared.value, list):
        for item in declared.nodes():
            if not (name := item.text()):
                raise OcError(Reason.SCHEMA_INVALID, "a collection name is not a scalar")
            collections.setdefault(name, (None, False, item.line))
    elif declared.value is not None and not isinstance(declared.value, dict):
        raise OcError(Reason.SCHEMA_INVALID, "collections are neither a mapping nor a list")
    for name, node in declared.mapping().items():
        link, output = node.get("permalink"), node.get("output")
        shown = name == "posts" or bool(output and (output.text() or "").casefold() in _TRUE)
        at = link.line if link else node.line
        collections[name] = (link.text() if link else None, shown, at)
    defaults = []
    for item in (root.get("defaults") or Node([], 1)).nodes():
        scope = [item.get("scope", key) for key in ("path", "type")]
        path, kind = ((node.text() if node else None) or "" for node in scope)
        values = {
            key: (value.text() or "", value.line)
            for key, value in (item.get("values") or Node(None, 1)).mapping().items()
        }
        defaults.append(Default(path, kind, values))
    link = root.get("permalink")
    return Config(
        collections,
        ((link.text() if link else None) or "date", link.line if link else 1),
        strings(root.get("exclude")),
        strings(root.get("include")),
        tuple(defaults),
    )


def slugify(text: str) -> str:
    """Jekyll's default mode: runs of anything but letters and digits become `-`."""
    return re.sub(r"[\W_]+", "-", text).strip("-").lower()


class SiteIndex:
    """One revision. Build with `SiteIndex.at`, or `updated` from an earlier one."""

    def __init__(self, tree: Tree, known: dict[tuple[str, str], Facts] | None = None) -> None:
        self.tree = tree
        self.revision = tree.revision
        self.reused = self.read_count = 0
        self.skipped: dict[str, R] = {}
        self._cache: dict[tuple[str, str], Facts] = {}
        self.facts = self._load(known or {})
        self._names = tree.files
        self._folders = {f for path in tree.files for f in _parents(path)}
        self._below: dict[str, list[str]] = {}
        for path in sorted(tree.entries):
            if self.regular_path(path) is not None:
                self._below.setdefault(dirname(path), []).append(path)
        self.config = self._read_config()
        lock = self._metadata("Gemfile.lock")
        self._bare = b" jekyll-optional-front-matter (" in lock
        self._readmes = b" jekyll-readme-index (" in lock
        self.kinds = {path: self._kind(path) for path in tree.files}
        self.pages: dict[str, Page] = {
            path: page for path in sorted(tree.files) if (page := self._page(path))
        }
        self.unknowns: set[tuple[str, str]] = {(c.value, p) for p, c in tree.problems.items()}
        unread = {R.INDEX_NOT_PARSED, R.INDEX_SKIPPED_SIZE, R.INDEX_BLOB_UNAVAILABLE}
        self.unknowns.update(
            (code.value, path) for path, code in self.skipped.items() if code in unread
        )
        self._conflicts: dict[str, set[str]] = {}
        self.urls = self._addresses()
        self._found: set[Reference] = set()
        self._reference_issues: dict[Reference, R] = {}
        self._glossary = {key for key, *_ in self.facts.get("_data/glossary.yml", _EMPTY).keys}
        for entry in self.tree.entries.values():
            if entry.target is not None and not entry.target.endswith("/"):
                self._add(entry.path, entry.target, "symlink", 1)
        self._link_marked()
        for path, facts in self.facts.items():
            self._link(path, facts)
        for path in self.pages:
            self._link_page(path)
        self._link_proofs()
        self._link_glossary()
        self._link_generated()
        link_science(self)
        self.references = tuple(sorted(self._found, key=_order))
        self._refuse_cycles()

    @classmethod
    def at(cls, repository: Path, commit: str) -> SiteIndex:
        return cls(Tree(repository, commit))

    def updated(self, repository: Path, commit: str) -> SiteIndex:
        """The index of another commit, reading only blobs this one has not read."""
        return SiteIndex(Tree(repository, commit), self._cache)

    # The RepositoryIndex protocol.

    def files(self) -> Sequence[IndexedFile]:
        return [IndexedFile(p, b, self.kinds[p]) for p, b in sorted(self._names.items())]

    def edges(self) -> Sequence[Edge]:
        found = {Edge(r.source, r.target, r.relation, r.line, r.resolved) for r in self.references}
        found.update(
            Edge(
                r.source, self.regular_path(r.target) or r.target, "study_input", r.line, r.resolved
            )
            for r in self.references
            if r.relation in ("figure_data", "table_data", "supporting_code")
        )
        return sorted(found, key=lambda e: (e.source, e.line, e.target, e.relation, e.resolved))

    def read(self, path: str) -> bytes:
        return self.tree.read(path)

    # Beyond the protocol.

    def locate(self, path: str, start: int, end: int) -> Locator:
        """Bind an inclusive line span to the original Git bytes."""
        return Locator(start, end, digest_bytes(line_span(self.read(path), start, end)))

    def require(self, revision: str) -> None:
        if revision != self.revision:
            raise OcError(R.INDEX_REVISION_STALE, "the index describes another revision")

    def page_at(self, url: str) -> Page:
        """The page served at an address, by address, redirect or source path."""
        wanted = url.split("#", 1)[0].split("?", 1)[0]
        path = self.urls.get(_address(wanted)) or (wanted if wanted in self.pages else None)
        if path is None:
            # A paper annotation is found by the work it annotates, which is not its address.
            named = {
                paper.path
                for paper in self.collection("papers")
                if not any(reason in _NOT_PUBLIC for reason, _ in paper.held)
                and url in (self.facts[paper.path].field(key) for key in ("paper_url", "pdf_url"))
            }
            path = named.pop() if len(named) == 1 else None
        if path is None:
            raise OcError(R.INDEX_PAGE_UNKNOWN, "no page has this address at this revision")
        return self.pages[path]

    def collection(self, name: str) -> list[Page]:
        return [page for page in self.pages.values() if page.collection == name]

    @property
    def digest(self) -> str:
        """Equal for equal content, however the index was built."""
        return digest_object("index.graph", self.to_dict())

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": "1.0",
            "revision": self.revision,
            "files": [
                {"path": e.path, "mode": e.mode, "blob": e.blob, "link": e.target,
                 "kind": self.inventory_kind(e.path),
                 "front_matter": [
                     {"key": key, "start_line": start, "end_line": end}
                     for key, start, end in facts.keys
                 ] if (facts := self.facts.get(e.path, _EMPTY)).front else []}
                for _, e in sorted(self.tree.entries.items())
            ],
            "pages": [page.to_dict() for page in self.pages.values()],
            "references": [reference.to_dict() for reference in self.references],
            "coverage": self.coverage(),
            "unknowns": self.unknown_list(),
        }  # fmt: skip

    def inventory_kind(self, path: str) -> str:
        entry = self.tree.entries[path]
        return self.kinds.get(path, "submodule" if entry.mode == SUBMODULE else "link")

    def regular_path(self, path: str) -> str | None:
        if path in self._names:
            return path
        entry = self.tree.entries.get(path)
        return entry.target if entry and entry.target in self._names else None

    def has_file(self, path: str) -> bool:
        return self.regular_path(path) is not None

    def unknown_list(self) -> list[dict[str, str]]:
        return [{"code": code, "path": path} for code, path in sorted(self.unknowns)]

    def coverage(self) -> list[dict[str, Any]]:
        """Files read and skipped, by file type. Skipped files stay visible."""
        rows: dict[str, dict[str, Any]] = {}
        for path, entry in self.tree.entries.items():
            row = rows.setdefault(suffix(path) or "(none)", {"files": 0, "read": 0, "skipped": {}})
            row["files"] += 1
            code = self.skipped.get(path)
            if path not in self._names:
                code = (
                    R.INDEX_SKIPPED_SUBMODULE if entry.mode == SUBMODULE else R.INDEX_SKIPPED_LINK
                )
            if code:
                row["skipped"][code.value] = row["skipped"].get(code.value, 0) + 1
            else:
                row["read"] += 1
        return [{"type": end, **row} for end, row in sorted(rows.items())]

    # Reading.

    def _load(self, known: dict[tuple[str, str], Facts]) -> dict[str, Facts]:
        wanted: dict[str, tuple[str, str]] = {}
        for path, blob in self.tree.files.items():
            reader = reader_for(path)
            if isinstance(reader, R):
                self.skipped[path] = reader
            else:
                wanted[path] = (reader, blob)
        distinct = {key: path for path, key in wanted.items()}
        sizes = self.tree.blob_sizes(distinct.values())
        fresh: list[tuple[tuple[str, str], str, int]] = []
        for key, path in distinct.items():
            size = sizes[key[1]]
            if size is None:
                self._cache[key] = Facts(problem=R.INDEX_BLOB_UNAVAILABLE)
            elif size > MAX_TEXT:
                self._cache[key] = Facts(problem=R.INDEX_SKIPPED_SIZE)
            elif key in known and known[key].problem != R.INDEX_BLOB_UNAVAILABLE:
                self._cache[key] = known[key]
                self.reused += 1
            else:
                fresh.append((key, path, size))

        batch: list[tuple[tuple[str, str], str]] = []
        total = 0
        for key, path, size in sorted(fresh):
            if total + size > MAX_SOURCE_BYTES:
                self._read_batch(batch)
                batch.clear()
                total = 0
            batch.append((key, path))
            total += size
        self._read_batch(batch)
        self.read_count = len(fresh)
        facts = {path: self._cache[key] for path, key in sorted(wanted.items())}
        self.skipped |= {path: f.problem for path, f in facts.items() if f.problem}
        return facts

    def _read_batch(self, batch: Sequence[tuple[tuple[str, str], str]]) -> None:
        if batch:
            self.tree.load([path for _, path in batch])
        for key, path in batch:
            try:
                self._cache[key] = read_facts(key[0], self.tree.read(path))
            except OcError as error:
                if error.code == EngineeringReason.ENGINEERING_FILE_UNAVAILABLE:
                    self._cache[key] = Facts(problem=R.INDEX_BLOB_UNAVAILABLE)
                else:
                    raise

    def _metadata(self, path: str) -> bytes:
        if path not in self.tree.files:
            return b""
        size = self.tree.blob_sizes((path,))[self.tree.files[path]]
        if size is None:
            raise OcError(R.INDEX_BLOB_UNAVAILABLE, "site configuration is unavailable", where=path)
        if size > MAX_TEXT:
            raise OcError(R.INDEX_SKIPPED_SIZE, "site configuration is too large", where=path)
        return self.tree.read(path)

    def _read_config(self) -> Config:
        try:
            return read_config(self._metadata("_config.yml").decode("utf-8-sig"))
        except UnicodeDecodeError:
            raise OcError(R.INDEX_NOT_PARSED, "site configuration is not UTF-8") from None

    # Classification.

    def _kind(self, path: str) -> str:
        """The vocabulary of `oc.engineering.scan`, so its consumers read this index too."""
        top, name, end = path.split("/", 1)[0], path.rsplit("/", 1)[-1], suffix(path)
        if path.startswith(ARCHIVES):
            return "evidence" if path.startswith(ARCHIVES[0]) else "vendored"
        if path.startswith(".github/workflows/"):
            return "workflow"
        if path == "_config.yml":
            return "config"
        if end in (".ots", ".sig", ".asc"):
            return "proof"
        script = end in (".py", ".rb", ".js", ".mjs", ".go", ".sh")
        if top == "tests" or (script and re.match(r"test_.+|.+(_test|\.test)\.\w+$", name)):
            return "test"
        kinds = {"_layouts": "template", "_includes": "template", "_data": "data",
                 "_sass": "style", "_drafts": "draft"}  # fmt: skip
        if top in kinds:
            return kinds[top]
        if self._is_page(path):
            return "style" if end in (".scss", ".css") else "page"
        if top == "methodology":
            return "experiment"
        if end in (".scss", ".css"):
            return "style"
        if script:
            return "script"
        return "document" if end in (".md", ".markdown") else "other"

    def _excluded(self, path: str) -> bool:
        return any(
            path == rule or fnmatchcase(path, rule) or path.startswith(rule.rstrip("/") + "/")
            for rule in self.config.exclude
        ) or path.startswith(("node_modules/", "vendor/"))

    def _by_plugin(self, path: str) -> bool:
        """A Markdown file without front matter that a locked GitHub Pages plugin serves."""
        folder, name = dirname(path), splitext(path.rsplit("/", 1)[-1])[0].upper()
        if suffix(path) not in (".md", ".markdown") or path not in self.facts:
            return False
        if path.startswith("_") or self.facts[path].front or self.facts[path].problem:
            return False
        if name == "README":
            beside = {p.rsplit("/", 1)[-1].lower() for p in self._below.get(folder, [])}
            taken = beside & {"index.html", "index.htm", "index.xhtml", "index.xml", "index.md"}
            return self._readmes and not taken
        return self._bare and name not in _NEVER_PAGES

    def _is_page(self, path: str) -> bool:
        front = self.facts.get(path, _EMPTY).front
        if self._excluded(path) or not (front or self._by_plugin(path)):
            return False
        parts = path.split("/")
        if parts[0].startswith("_"):
            if parts[0][1:] not in self.config.collections:
                return False
            parts = parts[1:]
        return all(
            part[0] not in "._#~" or part in self.config.include for part in parts if part
        ) and not path.endswith("~")

    def _collection_of(self, path: str) -> str:
        first = path.split("/", 1)[0]
        return first[1:] if first.startswith("_") and "/" in path else ""

    def value(self, path: str, key: str) -> tuple[str | None, str, int]:
        """A front matter value or its default, with the file and line that state it."""
        own = self.facts.get(path, _EMPTY).fields(key)
        if own:
            return own[0].value, path, own[0].line
        if key == "layout" and (span := self.facts.get(path, _EMPTY).span(key)):
            return None, path, span[0]
        kind = self._collection_of(path) or "pages"
        best: tuple[int, str, int] | None = None
        for rule in self.config.defaults:
            scope = rule.path.rstrip("/")
            inside = not scope or path == scope or path.startswith(scope + "/")
            weight = len(scope) * 2 + bool(rule.kind)
            if inside and rule.kind in ("", kind) and key in rule.values:
                if best is None or weight >= best[0]:
                    best = (weight, *rule.values[key])
        return (best[1], "_config.yml", best[2]) if best else (None, path, 1)

    # Pages and addresses.

    def _page(self, path: str) -> Page | None:
        facts = self.facts.get(path, _EMPTY)
        draft = path.startswith("_drafts/") and facts.front
        if not draft and not self._is_page(path):
            return None
        collection = "posts" if draft else self._collection_of(path)
        name = splitext(path.rsplit("/", 1)[-1])[0]
        dated = re.match(r"(\d+-\d+-\d+)-(.+)", name) if collection == "posts" else None
        slug = facts.field("slug") or (dated[2] if dated else name)
        override, declared_in, line = self.value(path, "permalink")
        if override is not None:
            template = override
            basis = "front_matter" if declared_in == path else "config_default"
        elif collection:
            link, _, line = self.config.collections[collection]
            template, basis = link or "/:collection/:path", "collection"
        else:
            template, line = self.config.permalink
            style, basis = template, "default"
            if suffix(path) not in _HTML:
                template = "/:path/:basename:output_ext"
            elif name == "index":
                template = "/:path/"
            else:
                pretty = style in ("pretty", "date", "none", "ordinal")
                template = "/:path/:basename" + (
                    "/" if style == "pretty" or style.endswith("/")
                    else ":output_ext" if pretty or style.endswith(":output_ext") else ""
                )  # fmt: skip
        if not facts.front and override is None:
            basis, line = "plugin", 1
            template = "/:path/" if name.upper() == "README" else template
        url = self._expand(template, path, name, slug, collection, dated[1] if dated else "")
        held = []
        if draft:
            held.append(("draft", "_drafts"))
        elif collection and not self.config.collections[collection][1]:
            held.append(("collection", collection))
        published, _, _ = self.value(path, "published")
        if published is not None:
            if published.casefold() in _FALSE:
                held.append(("unpublished", "false"))
            elif published.casefold() not in _TRUE:
                held.append(("publication_unknown", "published"))
        for key in ("embargo_until", "embargo_block"):
            if value := facts.field(key):
                held.append(("embargo", value))
        if collection == "posts" and not draft:
            held.append(("date", facts.field("date") or (dated[1] if dated else "")))
        aliases = tuple(f.value for f in facts.fields("redirect_from") if _local_url(f.value))
        return Page(path, url, basis, line, collection, slug, aliases, tuple(held))

    def _expand(
        self, template: str, path: str, name: str, slug: str, collection: str, date: str
    ) -> str | None:
        if not _local_url(template, placeholders=True):
            return None
        end = suffix(path)
        output = {".md": ".html", ".markdown": ".html", ".scss": ".css"}.get(end, end)
        folder = dirname(path)
        if collection:
            folder = join(folder.partition("/")[2], slugify(name))
        year, month, day = (date.split("-") + ["", "", ""])[:3]
        values = {
            "output_ext": output, "basename": name, "path": folder, "collection": collection,
            "name": slugify(name), "slug": slugify(slug), "title": slugify(slug),
            "year": year, "month": month, "day": day,
        }  # fmt: skip
        missing = False

        def fill(match: re.Match[str]) -> str:
            nonlocal missing
            missing |= match[1] not in values or (match[1] in ("year", "month", "day") and not year)
            return values.get(match[1], "")

        url = re.sub(r":([a-z_]+)", fill, template)
        if missing:
            return None
        address = re.sub(r"/{2,}", "/", "/" + url)
        return address if _local_url(address) else None

    def _addresses(self) -> dict[str, str]:
        """Address to source. Two sources for one address is a conflict, not a choice."""
        claims: dict[str, set[str]] = {}
        for path, page in self.pages.items():
            if page.url is None or any(
                not _local_url(f.value) for f in self.facts[path].fields("redirect_from")
            ):
                self.unknowns.add((R.INDEX_URL_UNRESOLVED.value, path))
            if any(reason == "publication_unknown" for reason, _ in page.held):
                self.unknowns.add((R.INDEX_PUBLICATION_UNRESOLVED.value, path))
            if page.url is None or any(reason in _NOT_PUBLIC for reason, _ in page.held):
                continue
            for url in (page.url, *page.aliases):
                claims.setdefault(_address(url), set()).add(path)
        found = {}
        for url, paths in claims.items():
            if len(paths) == 1:
                found[url] = next(iter(paths))
            else:
                self._conflicts[url] = paths
                self.unknowns.update((R.INDEX_URL_CONFLICT.value, path) for path in paths)
        return found

    # References.

    def _add(
        self,
        source: str,
        target: str,
        relation: str,
        line: int,
        sure: bool = True,
        key: str = "",
        issue: R | None = None,
    ) -> None:
        if source == target and relation not in ("includes", "layout"):
            return
        reference = Reference(source, target, relation, line, sure, key)
        self._found.add(reference)
        if not sure:
            issue = issue or R.INDEX_REFERENCE_DYNAMIC
            self._reference_issues[reference] = issue
            self.unknowns.add((issue.value, source))
        elif not target.endswith("/") and not self.has_file(target):
            self.unknowns.add((R.INDEX_REFERENCE_MISSING.value, source))

    def reference_issue(self, reference: Reference) -> R:
        return self._reference_issues.get(reference, R.INDEX_REFERENCE_DYNAMIC)

    def _term(self, path: str, fact: Fact) -> None:
        issue = None if fact.value in self._glossary else R.INDEX_REFERENCE_MISSING
        self._add(path, "_data/glossary.yml", "term", fact.line, issue is None, fact.value, issue)

    def _link(self, path: str, facts: Facts) -> None:
        for fact in facts.found:
            match fact.relation:
                case "include" | "include_cached" | "include_relative":
                    base = dirname(path) if fact.relation == "include_relative" else "_includes"
                    try:
                        name = safe_relpath(fact.value).as_posix()
                    except OcError:
                        name = ""
                    if not name or "{{" in name:
                        self._add(path, (base or ".") + "/", "includes", fact.line, False)
                    else:
                        self._add(path, join(base, name), "includes", fact.line)
                case "site":
                    self._site(path, fact)
                case "address":
                    self._address_link(path, fact)
                case "address_dynamic":
                    self._add(path, "./", "links", fact.line, False)
                case "link" | "post_url":
                    self._liquid_link(path, fact)
                case "term":
                    self._term(path, fact)
                case "sass":
                    self._sass(path, fact)
                case "import":
                    self._import(path, fact)
                case "path":
                    self._mention(path, fact, facts.writes)

    def _site(self, path: str, fact: Fact) -> None:
        name, _, rest = fact.value.partition(".")
        if name in self.config.collections and f"_{name}" in self._folders:
            self._add(path, f"_{name}/", "lists", fact.line)
        if name != "data":
            return
        base = "_data"
        parts = rest.split(".") if rest else []
        if not parts and (key := re.fullmatch(r"""(["'])([\w-]+)\1""", fact.detail.strip())):
            parts = [key[2]]
        for number, part in enumerate(parts):
            found = [t for end in ("yml", "yaml", "json", "csv")
                     if self.has_file(t := f"{base}/{part}.{end}")]  # fmt: skip
            if found:
                if f"{base}/{part}" in self._folders:
                    found.append(f"{base}/{part}/")
                issue = R.INDEX_REFERENCE_AMBIGUOUS if len(found) > 1 else None
                selection = parts[number + 1] if number + 1 < len(parts) else fact.detail
                if not rest:
                    selection = ""
                for target in found:
                    self._add(path, target, "data", fact.line, issue is None, selection, issue)
                return
            if f"{base}/{part}" not in self._folders:
                if part not in ("size", "first", "last"):
                    self._add(path, f"{base}/{part}.yml", "data", fact.line, key=fact.detail)
                return
            base = f"{base}/{part}"
        self._add(path, base + "/", "data", fact.line, not fact.detail)

    def _liquid_link(self, path: str, fact: Fact) -> None:
        if not fact.value or re.search(r"\s|[{}%]", fact.value):
            self._add(path, "./", "links", fact.line, False)
            return
        try:
            name = safe_relpath(fact.value).as_posix()
        except OcError:
            self._add(path, "./", "links", fact.line, False)
            return
        if fact.relation == "link":
            self._add(path, name, "links", fact.line)
            return
        posts = [p for p in self.pages if p.startswith("_posts/") and splitext(p[7:])[0] == name]
        if len(posts) == 1:
            self._add(path, posts[0], "links", fact.line)
        else:
            self._add(path, "_posts/", "links", fact.line, False)

    def _address_link(self, path: str, fact: Fact) -> None:
        """A link to one of our own pages or files. Other sites are not files here."""
        value = fact.value.split("#", 1)[0].split("?", 1)[0]
        if not value or re.match(r"[a-z][a-z0-9+.-]*:|//", value, re.I):
            return
        style = self.kinds.get(path) == "style"
        local = value.lstrip("/") if value.startswith("/") else normpath(join(dirname(path), value))
        if value.startswith("/") and (conflicts := self._conflicts.get(_address(value))):
            for candidate in sorted(conflicts):
                self._add(path, candidate, "links", fact.line, False, issue=R.INDEX_URL_CONFLICT)
        elif value.startswith("/") and (target := self.urls.get(_address(value))):
            asset = self.kinds[target] == "style"
            self._add(path, target, "asset" if asset else "links", fact.line)
        elif self.has_file(local):
            page = self.kinds.get(local) in ("page", "document")
            self._add(path, local, "links" if page and not style else "asset", fact.line)

    def _sass(self, path: str, fact: Fact) -> None:
        folder, _, name = fact.value.rpartition("/")
        places = [
            normpath(join(base, folder, prefix + name + end))
            for base in (dirname(path), "_sass")
            for prefix in ("_", "")
            for end in (".scss", ".sass", "")
        ]
        missing = normpath(join("_sass", folder, f"_{name}.scss"))
        target = next((place for place in places if place in self._names), missing)
        self._add(path, target, "imports", fact.line)

    def _import(self, path: str, fact: Fact) -> None:
        here, name = dirname(path), fact.value
        if suffix(path) == ".py":
            level = len(name) - len(name.lstrip("."))
            for _ in range(level - 1):
                here = dirname(here)
            stem = name.lstrip(".").replace(".", "/")
            places = [join(base, stem + end) for base in (here, "")
                      for end in (".py", "/__init__.py") if stem]  # fmt: skip
        elif name.startswith(".") or suffix(path) == ".rb":
            stem = normpath(join(here, name))
            places = [stem, stem + suffix(path), stem + ".json", stem + "/index.js"]
        else:
            return
        for place in places:
            if place in self._names:
                self._add(path, place, "imports", fact.line)
                return

    def _mention(self, path: str, fact: Fact, writes: bool) -> None:
        workflow = self.kinds[path] == "workflow"
        relation = {"workflow": "runs", "test": "tests"}.get(self.kinds[path], "mentions")
        token = fact.value.lstrip("/")
        here = dirname(path) if not workflow else fact.detail
        if "*" in token:
            folder = token.split("*", 1)[0].rpartition("/")[0]
            if folder in self._folders:
                self._add(path, folder + "/", relation, fact.line, False)
            return
        for target in (normpath(token or "."), normpath(join(here, token))):
            if token.endswith("/") and target in self._folders and target != ".":
                self._add(path, target + "/", relation, fact.line)
                return
            if target in self._names:
                self._add(path, target, relation, fact.line)
                made = self.kinds[target] == "data" or (
                    target in self.pages and not self.pages[target].collection
                )
                if writes and relation == "mentions" and made:
                    self._suggest_writer(target, path)
                return

    def _link_page(self, path: str) -> None:
        facts, page = self.facts[path], self.pages[path]
        self._add(path, "_config.yml", "config", 1)
        layout, stated_in, line = self.value(path, "layout")
        styled = self.kinds[path] == "style"  # Jekyll never puts a style sheet in a layout
        if layout is not None and layout not in _NO_LAYOUT and not styled:
            self._layout(path, layout, line if stated_in == path else 1)
        for key, collection in _MEMBERS.items():
            for fact in facts.fields(key):
                if fact.value not in ("true", "false"):
                    self._member(path, collection, fact.value, fact.line)
        for key in ("section", "section_slug"):
            for fact in facts.fields(key):
                self._add(path, "_data/sections.yml", "data", fact.line, key=fact.value)
        for fact in facts.fields("glossary_terms"):
            self._term(path, fact)
        axis, value = facts.field("axis"), facts.fields("axis_value")
        if value and axis == "glossary":
            self._add(path, "_data/glossary.yml", "data", value[0].line, key=value[0].value)
        elif value and axis in _AXES:
            self._member(path, _AXES[axis], value[0].value, value[0].line)
        for fact in facts.fields("list_slug"):
            self._member(path, "lists", fact.value, fact.line)
        if page.collection == "lists":
            for fact in facts.fields("entries"):
                self._entry(path, fact)

    def _entry(self, path: str, fact: Fact) -> None:
        found = [
            p.path
            for p in self.pages.values()
            if p.collection == "posts" and p.slug == fact.value and p.path[:7] == "_posts/"
        ]
        if len(found) > 1:
            self._add(path, "_posts/", "entry", fact.line, False)
        else:
            self._add(path, (found or [f"_posts/{fact.value}.md"])[0], "entry", fact.line)

    def _member(self, path: str, collection: str, slug: str, line: int) -> None:
        if f"_{collection}" not in self._folders or not re.fullmatch(r"[\w.-]+", slug):
            return
        named = [p for p in self._below.get(f"_{collection}", [])
                 if self.facts.get(p, _EMPTY).field("slug") == slug]  # fmt: skip
        if len(named) > 1:
            self._add(path, f"_{collection}/", "member", line, False)
        else:
            self._add(path, (named or [f"_{collection}/{slug}.md"])[0], "member", line)

    def _layout(self, path: str, name: str, line: int) -> None:
        if not re.fullmatch(r"[\w.-]+", name) or name in (".", ".."):
            self._add(path, "_layouts/", "layout", line, False)
            return
        found = [f for f in self._below.get("_layouts", [])
                 if splitext(f)[0] == f"_layouts/{name}"]  # fmt: skip
        issue = R.INDEX_REFERENCE_AMBIGUOUS if len(found) > 1 else None
        for target in found or [f"_layouts/{name}.html"]:
            self._add(path, target, "layout", line, issue is None, issue=issue)

    def _link_proofs(self) -> None:
        """Timestamps and signatures belong to the document they were made for."""
        slugs = {p.slug: p.path for p in self.pages.values()
                 if p.collection == "posts" and not p.path.startswith("_drafts/")}  # fmt: skip
        for path, kind in self.kinds.items():
            if kind != "proof":
                if path.startswith("_layouts/"):
                    for fact in self.facts.get(path, _EMPTY).fields("layout"):
                        if fact.value not in _NO_LAYOUT:
                            self._layout(path, fact.value, fact.line)
                continue
            beside = splitext(path)[0]
            stem = beside.rsplit("/", 1)[-1]
            target = beside if beside in self._names else slugs.get(stem)
            if target is None:
                target = next((slugs[part] for part in path.split("/") if part in slugs), None)
            if target:
                self._add(path, target, "proves", 1)

    def _link_glossary(self) -> None:
        """The same three routes as `_includes/reading-terms.html`, plus `next` readings."""
        by_slug = {page.slug: page.path for page in self.pages.values()
                   if page.collection in ("posts", "papers") and page.held[:1] != (("draft",
                   "_drafts"),)}  # fmt: skip
        topics = "_data/learning_topics.yml"
        for fact in self.facts.get(topics, _EMPTY).found:
            if fact.relation == "terms":
                self._term(topics, fact)
                if fact.detail in by_slug:
                    self._add(by_slug[fact.detail], topics, "data", 1, key=fact.detail)
            elif fact.relation == "next":
                target = by_slug.get(fact.value, f"_papers/{fact.value}.md")
                self._add(topics, target, "next", fact.line, key=fact.detail)
        for path in by_slug.values():
            for fact in self.facts[path].fields("tags"):
                if fact.value in self._glossary:
                    self._term(path, fact)

    def _link_marked(self) -> None:
        """A marker in the file settles its generator."""
        for path, facts in self.facts.items():
            for fact in facts.found:
                if fact.relation == "generated_by" and self.kinds[path] != "template":
                    target = normpath(fact.value)
                    if target in self._names:
                        self._add(path, target, "written_by", fact.line)

    def _suggest_writer(self, path: str, script: str) -> None:
        """The script may produce this file. Text alone cannot settle it."""
        if Reference(path, script, "written_by", 1) not in self._found:
            self._add(path, script, "written_by", 1, False)

    def _link_generated(self) -> None:
        """A path pattern in a script's documentation suggests what it writes."""
        folders: dict[str, list[str]] = {}
        for path in self._names:
            if not path.startswith(ARCHIVES):
                folders.setdefault(path.split("/", 1)[0], []).append(path)
        for path, facts in self.facts.items():
            for fact in facts.found:
                if fact.relation == "output" and facts.writes and fact.value[0] != "_":
                    pattern = _output_pattern(fact.value)
                    for name in folders.get(fact.value.split("/", 1)[0], []):
                        if pattern.fullmatch(name):
                            self._suggest_writer(name, path)

    def origin(self, path: str) -> str:
        found = [r.resolved for r in self.uses(path) if r.relation == "written_by"]
        return "generated" if any(found) else "possibly_generated" if found else "source"

    def uses(self, path: str) -> list[Reference]:
        if not hasattr(self, "_by_source"):
            self._by_source: dict[str, list[Reference]] = {}
            for reference in self.references:
                self._by_source.setdefault(reference.source, []).append(reference)
        return self._by_source.get(path, [])

    def users(self, path: str) -> list[Reference]:
        """References to this file or to a folder above it."""
        if not hasattr(self, "_by_target"):
            self._by_target: dict[str, list[Reference]] = {}
            for reference in self.references:
                self._by_target.setdefault(reference.target, []).append(reference)
        names = [path, "./", *(folder + "/" for folder in _parents(path))]
        return [r for name in names for r in self._by_target.get(name, [])]

    def _refuse_cycles(self) -> None:
        """Layouts and includes that reach themselves have no page to explain."""
        graph: TopologicalSorter[str] = TopologicalSorter()
        for edge in self.references:
            if edge.relation in ("includes", "layout", "symlink") and edge.resolved:
                graph.add(edge.source, edge.target)
        try:
            graph.prepare()
        except CycleError as error:
            raise OcError(
                R.INDEX_CYCLE, "a template reaches itself", where=error.args[1][0]
            ) from None


def _local_url(text: str, *, placeholders: bool = False) -> bool:
    if not text or text.startswith("//") or re.search(r"[\s\\?#{}]", text):
        return False
    if not placeholders and ":" in text:
        return False
    if placeholders and ("://" in text or re.match(r"[A-Za-z][A-Za-z0-9+.-]*:", text)):
        return False
    return not any(part in (".", "..") for part in text.split("/"))


def _output_pattern(text: str) -> re.Pattern[str]:
    """`feed/<slug>.{bib,ris}` as an expression. `...` at the end matches anything below."""
    parts = []
    for piece in re.split(r"(<[^>]+>|\{[^}]+\}|\*+|\.\.\.$)", text):
        if piece.startswith("<") or piece.startswith("*"):
            parts.append("[^/]+")
        elif piece.startswith("{"):
            parts.append("(?:" + "|".join(re.escape(x) for x in piece[1:-1].split(",")) + ")")
        else:
            parts.append(".+" if piece == "..." else re.escape(piece))
    return re.compile("".join(parts))


def _address(url: str) -> str:
    """One form for an address with and without a trailing slash or index file."""
    url = re.sub(r"^https?://(?:www\.)?onconsensus\.com(?=/|$)", "", url) or "/"
    url = re.sub(r"(?:/index)?\.html$", "", url) or "/"
    return url.rstrip("/") or "/"


def _parents(path: str) -> Iterable[str]:
    while path := dirname(path):
        yield path


def _order(reference: Reference) -> tuple[Any, ...]:
    return tuple(getattr(reference, name) for name in ("source", "line", "relation", "target",
                                                       "key", "resolved"))  # fmt: skip
