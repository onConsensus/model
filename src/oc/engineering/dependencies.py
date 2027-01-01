"""Read-only, offline dependency and workflow pin inventory."""

from __future__ import annotations

import re
import tomllib
from collections.abc import Iterator
from pathlib import PurePosixPath
from typing import Any

from oc.core.canonical import digest_bytes, digest_object
from oc.core.errors import OcError
from oc.core.interfaces import RepositoryIndex
from oc.core.schema import validate
from oc.engineering.compatibility import workflow_dependencies
from oc.engineering.languages import strict_json
from oc.engineering.scan import OPAQUE

_EXACT = re.compile(r"(?:v)?[0-9]+(?:\.[0-9]+){1,3}(?:[-+][\w.-]+)?")
_REQUIREMENT = re.compile(r"\s*([\w.-]+)(?:\[[^]]*\])?\s*(.*)")
_HASH = re.compile(r"(?:^|\s)--hash=sha256:[0-9a-f]{64}(?=\s|$)")
_NAME = re.compile(r"[@A-Za-z0-9_.+-]+(?:/[A-Za-z0-9_.+~-]+)*")


def _logical(text: str) -> Iterator[tuple[int, str]]:
    start = 1
    parts: list[str] = []
    for line, raw in enumerate(text.splitlines(), 1):
        content = raw.split(" #", 1)[0].strip()
        if not content or content.startswith("#"):
            continue
        if not parts:
            start = line
        parts.append(content.rstrip("\\"))
        if not content.endswith("\\"):
            yield start, " ".join(parts)
            parts.clear()
    if parts:
        yield start, ""


def _python(text: str) -> Iterator[tuple[int, str, str]]:
    for line, raw in _logical(text):
        found = _REQUIREMENT.fullmatch(raw)
        if found is None:
            yield line, "", "UNRESOLVED"
            continue
        name, spec = found.groups()
        pin = re.match(r"==\s*([^\s;]+)", spec)
        exact = bool(pin and _EXACT.fullmatch(pin[1]))
        state = (
            "PIN_AND_HASH" if exact and _HASH.search(raw) else "EXACT_PIN" if exact else "UNPINNED"
        )
        yield line, name, state


def _cargo(text: str) -> Iterator[tuple[int, str, str]]:
    data = tomllib.loads(text)
    for section in ("dependencies", "dev-dependencies", "build-dependencies"):
        for name, value in data.get(section, {}).items():
            if isinstance(value, dict) and "git" in value:
                rev = value.get("rev")
                yield (
                    1,
                    name,
                    "EXACT_PIN"
                    if isinstance(rev, str)
                    and re.fullmatch(
                        r"[a-fA-F0-9]{40}",
                        rev,
                    )
                    else "UNPINNED",
                )
            elif isinstance(value, dict) and "path" in value:
                yield 1, name, "LOCAL_REFERENCE"
            else:
                version = value if isinstance(value, str) else value.get("version", "")
                yield (
                    1,
                    name,
                    "EXACT_PIN"
                    if isinstance(version, str)
                    and version.startswith("=")
                    and (_EXACT.fullmatch(version[1:].strip()))
                    else "UNPINNED",
                )
    if "target" in data or "workspace" in data:
        yield 1, "", "UNRESOLVED"


def _npm(text: str) -> Iterator[tuple[int, str, str]]:
    data = strict_json(text)
    if not isinstance(data, dict):
        raise ValueError("package document is not an object")
    for section in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"):
        entries = data.get(section, {})
        if not isinstance(entries, dict):
            raise ValueError("dependencies are not an object")
        for name, version in entries.items():
            state = (
                "EXACT_PIN"
                if isinstance(version, str) and _EXACT.fullmatch(version)
                else "UNPINNED"
            )
            yield 1, name, state


def _gomod(text: str) -> Iterator[tuple[int, str, str]]:
    grouped = False
    for line, raw in enumerate(text.splitlines(), 1):
        value = raw.split("//", 1)[0].strip()
        if re.fullmatch(r"require\s*\(", value):
            grouped = True
        elif grouped and value == ")":
            grouped = False
        elif grouped or value.startswith("require "):
            parts = value.removeprefix("require ").split()
            if len(parts) != 2:
                yield line, "", "UNRESOLVED"
            else:
                yield line, parts[0], "EXACT_PIN" if _EXACT.fullmatch(parts[1]) else "UNPINNED"
        elif value.startswith(("replace", "exclude")):
            yield line, "", "UNRESOLVED"


def _ruby(text: str) -> Iterator[tuple[int, str, str]]:
    for line, raw in enumerate(text.splitlines(), 1):
        match = re.match(r"""\s*gem\s+["']([\w.-]+)["']\s*(.*)""", raw)
        if match:
            pin = re.match(r"""\s*,\s*["']=\s*([^"']+)["']\s*(?:#.*)?$""", match[2])
            yield line, match[1], "EXACT_PIN" if pin and _EXACT.fullmatch(pin[1]) else "UNPINNED"
        elif re.match(r"\s*(?:eval_gemfile|gemspec|gem\s)", raw):
            yield line, "", "UNRESOLVED"


def _project(text: str) -> Iterator[tuple[int, str, str]]:
    data = tomllib.loads(text)
    project = data.get("project", {})
    build = data.get("build-system", {})
    sources = [
        project.get("dependencies", []),
        build.get("requires", []),
        *project.get("optional-dependencies", {}).values(),
    ]
    for group in sources:
        if not isinstance(group, list) or not all(isinstance(item, str) for item in group):
            raise ValueError("Python requirements are not a list of strings")
        for _, name, state in _python("\n".join(group)):
            yield 1, name, state


_READERS = {
    "pyproject.toml": ("python", _project, ("uv.lock", "poetry.lock", "pdm.lock")),
    "Cargo.toml": ("cargo", _cargo, ("Cargo.lock",)),
    "package.json": ("npm", _npm, ("package-lock.json", "pnpm-lock.yaml", "yarn.lock")),
    "go.mod": ("go", _gomod, ("go.sum",)),
    "Gemfile": ("ruby", _ruby, ("Gemfile.lock",)),
}


def inventory(index: RepositoryIndex) -> dict[str, Any]:
    """Describe declared integrity controls without exposing URLs or running resolution."""
    files = {file.path: file for file in index.files()}
    manifests = []
    for path in sorted(files):
        if path.startswith(OPAQUE):
            continue
        item = PurePosixPath(path)
        locks: tuple[str, ...]
        if files[path].kind == "workflow":
            ecosystem, reader, locks = "actions", None, ()
        elif item.name.startswith("requirements") and item.suffix == ".txt":
            ecosystem, reader, locks = "python", _python, ()
        elif item.name in _READERS:
            ecosystem, reader, locks = _READERS[item.name]
        else:
            continue
        source = None
        try:
            source = index.read(path)
            text = source.decode("utf-8")
            claims = (
                list(reader(text))
                if reader
                else [(line, "", state) for line, state in workflow_dependencies(path, text)]
            )
        except (OcError, UnicodeDecodeError, ValueError, TypeError, AttributeError, RecursionError):
            claims = [(1, "", "UNRESOLVED")]
        manifests.append(
            {
                "path": path,
                "ecosystem": ecosystem,
                "source_digest": digest_bytes(source) if source is not None else None,
                "declared_locks": [
                    target for lock in locks if (target := (item.parent / lock).as_posix()) in files
                ],
                "observations": [
                    {"name": name if _NAME.fullmatch(name) else None, "line": line, "state": state}
                    for line, name, state in sorted(set(claims))
                ],
            }
        )
    body = {
        "schema_version": "1.0",
        "revision": index.revision,
        "manifests": manifests,
        "advisories_checked": False,
        "artifact_integrity_verified": False,
    }
    report = body | {"inventory_digest": digest_object("engineering.dependencies", body)}
    validate(report, "v1/engineering/dependencies.schema.json")
    return report
