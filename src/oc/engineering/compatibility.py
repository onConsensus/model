"""Read-only API, schema and maintenance checks at two pinned revisions."""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

from oc.core.canonical import digest_object
from oc.core.errors import OcError
from oc.core.interfaces import RepositoryIndex
from oc.core.paths import safe_relpath
from oc.core.schema import validate
from oc.engineering.impact import Graph
from oc.engineering.languages import strict_json
from oc.engineering.reasons import EngineeringReason as R
from oc.engineering.workflows import parse_workflow

_SCHEMA_COMPOSITIONS = {
    "$ref",
    "$dynamicRef",
    "allOf",
    "anyOf",
    "oneOf",
    "not",
    "if",
    "then",
    "else",
    "dependentSchemas",
    "dependentRequired",
    "propertyNames",
    "contains",
    "prefixItems",
    "unevaluatedProperties",
    "unevaluatedItems",
}
_MAPPING_NODES = ("properties", "$defs", "definitions", "patternProperties")
_LOWER = ("minimum", "exclusiveMinimum", "minLength", "minItems", "minProperties")
_UPPER = ("maximum", "exclusiveMaximum", "maxLength", "maxItems", "maxProperties")


def _python_api(tree: ast.Module | ast.ClassDef, scope: str = "") -> dict[str, str]:
    api: dict[str, str] = {}
    exported = None
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "__all__" for target in node.targets
            )
            and isinstance(node.value, ast.Tuple | ast.List)
            and all(
                isinstance(item, ast.Constant) and isinstance(item.value, str)
                for item in node.value.elts
            )
        ):
            exported = {item.value for item in node.value.elts if isinstance(item, ast.Constant)}
    for node in tree.body:
        if isinstance(node, ast.Import | ast.ImportFrom) and exported is not None:
            for entry in node.names:
                local = entry.asname or entry.name.split(".")[0]
                if local in exported:
                    prefix = (
                        "." * node.level + (node.module or "")
                        if isinstance(node, ast.ImportFrom)
                        else ""
                    )
                    api[f"{scope}{local}"] = f"import:{prefix}:{entry.name}"
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            continue
        if exported is not None and node.name not in exported:
            continue
        if (
            exported is None
            and node.name.startswith("_")
            and (not scope or node.name != "__init__")
        ):
            continue
        name = f"{scope}{node.name}"
        fields: tuple[ast.AST, ...]
        if isinstance(node, ast.ClassDef):
            fields = (*node.bases, *node.keywords, *node.decorator_list, *node.type_params)
            api.update(_python_api(node, name + "."))
        else:
            fields = (node.args, *node.decorator_list, *node.type_params)
            if node.returns is not None:
                fields += (node.returns,)
        api[name] = type(node).__name__ + ":" + ":".join(ast.dump(field) for field in fields)
    return api


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


def _choices(value: Any) -> set[str]:
    return (
        {json.dumps(item, sort_keys=True) for item in value} if isinstance(value, list) else set()
    )


def _schema_changes(old: Any, new: Any, at: str = "#") -> Iterator[tuple[str, str]]:
    if old == new:
        return
    if type(new) is bool or type(old) is bool:
        if new is not True and old is not False:
            yield R.ENGINEERING_SCHEMA_NARROWED, at
        return
    before, after = _map(old), _map(new)
    if any(before.get(key) != after.get(key) for key in _SCHEMA_COMPOSITIONS):
        yield R.ENGINEERING_SCHEMA_SCOPE_UNKNOWN, at
    previous_types, next_types = (data.get("type", []) for data in (before, after))
    old_types = {previous_types} if isinstance(previous_types, str) else set(previous_types)
    new_types = {next_types} if isinstance(next_types, str) else set(next_types)
    if "number" in new_types:
        new_types.add("integer")
    if "number" in old_types:
        old_types.add("integer")
    if (
        (new_types and (not old_types or not old_types <= new_types))
        or (
            "enum" in after
            and ("enum" not in before or not _choices(before["enum"]) <= _choices(after["enum"]))
        )
        or ("const" in after and ("const" not in before or before["const"] != after["const"]))
        or (
            after.get("additionalProperties") is False
            and before.get("additionalProperties") is not False
        )
        or ("pattern" in after and before.get("pattern") != after["pattern"])
        or (after.get("uniqueItems") is True and before.get("uniqueItems") is not True)
    ):
        yield R.ENGINEERING_SCHEMA_NARROWED, at
    for key in _LOWER:
        if key in after and (key not in before or after[key] > before[key]):
            yield R.ENGINEERING_SCHEMA_NARROWED, f"{at}/{key}"
    for key in _UPPER:
        if key in after and (key not in before or after[key] < before[key]):
            yield R.ENGINEERING_SCHEMA_NARROWED, f"{at}/{key}"
    for name in set(after.get("required", ())) - set(before.get("required", ())):
        yield R.ENGINEERING_SCHEMA_REQUIRED_ADDED, f"{at}/properties/{_escape(name)}"
    for key in _MAPPING_NODES:
        left, right = _map(before.get(key)), _map(after.get(key))
        for name in left.keys() & right.keys():
            yield from _schema_changes(left[name], right[name], f"{at}/{key}/{_escape(name)}")
        for name in left.keys() - right.keys():
            if key != "properties" or after.get("additionalProperties") is False:
                yield R.ENGINEERING_SCHEMA_NARROWED, f"{at}/{key}/{_escape(name)}"
        if key == "properties":
            for name in right.keys() - left.keys():
                yield from _schema_changes(
                    before.get("additionalProperties", True),
                    right[name],
                    f"{at}/{key}/{_escape(name)}",
                )
    yield from _schema_changes(
        before.get("additionalProperties", True),
        after.get("additionalProperties", True),
        f"{at}/additionalProperties",
    )
    if "items" in after:
        yield from _schema_changes(before.get("items", True), after["items"], f"{at}/items")


def _escape(name: str) -> str:
    return name.replace("~", "~0").replace("/", "~1")


def _breaks(path: str, previous: bytes | None, current: bytes | None) -> set[tuple[str, str]]:
    if previous is None or previous == current:
        return set()
    try:
        if path.endswith(".py"):
            before = _python_api(ast.parse(previous))
            after = _python_api(ast.parse(current)) if current is not None else {}
            return {(R.ENGINEERING_API_REMOVED, key) for key in before.keys() - after.keys()} | {
                (R.ENGINEERING_API_SIGNATURE_CHANGED, key)
                for key in before.keys() & after.keys()
                if before[key] != after[key]
            }
        if path.endswith(".schema.json"):
            if current is None:
                return {(R.ENGINEERING_SCHEMA_NARROWED, "#")}
            old_schema, new_schema = strict_json(previous), strict_json(current)
            if not isinstance(old_schema, dict | bool) or not isinstance(new_schema, dict | bool):
                return {(R.ENGINEERING_COMPATIBILITY_UNKNOWN, "")}
            return set(_schema_changes(old_schema, new_schema))
    except (SyntaxError, ValueError, RecursionError, TypeError):
        return {(R.ENGINEERING_COMPATIBILITY_UNKNOWN, "")}
    return {(R.ENGINEERING_COMPATIBILITY_UNKNOWN, "")}


def workflow_dependencies(path: str, text: str) -> Iterator[tuple[int, str]]:
    """Classify literal action references without returning an external URL."""
    for job in parse_workflow(path, text).jobs:
        dependencies = [(job.line, job.reusable), *((step.line, step.uses) for step in job.steps)]
        for line, reference in dependencies:
            if not reference:
                continue
            if reference.startswith("./"):
                yield line, "LOCAL_REFERENCE"
                continue
            _, _, version = reference.rpartition("@")
            pattern = (
                r"sha256:[0-9a-f]{64}" if reference.startswith("docker://") else r"[0-9a-fA-F]{40}"
            )
            yield line, "EXACT_PIN" if re.fullmatch(pattern, version) else "UNPINNED"


def assess_changes(
    base: RepositoryIndex, head: RepositoryIndex, paths: Sequence[str]
) -> dict[str, Any]:
    """Potential interface breaks, test mappings and dependency pinning for selected paths."""
    selected = sorted({safe_relpath(path).as_posix() for path in paths})
    if not selected:
        raise OcError(R.ENGINEERING_FILE_UNKNOWN, "no path was selected")
    before, after = ({file.path: file for file in index.files()} for index in (base, head))
    graph = Graph(head)
    findings: list[dict[str, Any]] = []
    maintenance: list[dict[str, Any]] = []
    unread = getattr(head, "unscanned", {})
    dependencies: dict[str, list[Any]] = {path: [] for path in selected}
    for edge in graph.edges:
        if edge.source in dependencies and (not edge.resolved or graph.missing(edge)):
            dependencies[edge.source].append(edge)
    for path in selected:
        try:
            previous = base.read(path) if path in before else None
            current = head.read(path) if path in after else None
        except OcError:
            findings.append(
                {"path": path, "code": R.ENGINEERING_FILE_UNAVAILABLE, "subject": "", "line": None}
            )
            continue
        if previous is None and current is None:
            findings.append(
                {"path": path, "code": R.ENGINEERING_FILE_UNKNOWN, "subject": "", "line": None}
            )
            continue
        findings.extend(
            {"path": path, "code": code, "subject": subject, "line": None}
            for code, subject in sorted(_breaks(path, previous, current))
        )
        if current is None:
            continue
        users = graph.users(path)
        tests = sorted(
            {
                edge.source
                for edge in users
                if edge.resolved and edge.target == path and graph.kinds.get(edge.source) == "test"
            }
        )
        if path in unread:
            findings.append({"path": path, "code": str(unread[path]), "subject": "", "line": None})
        findings.extend(
            {
                "path": path,
                "code": R.ENGINEERING_REFERENCE_DYNAMIC
                if not edge.resolved
                else R.ENGINEERING_REFERENCE_MISSING,
                "subject": edge.target,
                "line": edge.line,
            }
            for edge in dependencies[path]
        )
        if graph.kinds[path] == "workflow" and path not in unread:
            try:
                findings.extend(
                    {
                        "path": path,
                        "code": R.ENGINEERING_MUTABLE_DEPENDENCY,
                        "subject": "",
                        "line": line,
                    }
                    for line, status in workflow_dependencies(path, current.decode("utf-8"))
                    if status == "UNPINNED"
                )
            except (OcError, UnicodeDecodeError):
                findings.append(
                    {"path": path, "code": R.ENGINEERING_NOT_SCANNED, "subject": "", "line": None}
                )
        maintenance.append(
            {
                "path": path,
                "blob_digest": after[path].blob_digest,
                "lines": current.count(b"\n") + int(bool(current) and not current.endswith(b"\n")),
                "dependents": len({edge.source for edge in users}),
                "tests": tests,
            }
        )
    findings.sort(key=lambda item: (item["path"], item["code"], item["subject"], item["line"] or 0))
    body = {
        "schema_version": "1.0",
        "base_revision": base.revision,
        "revision": head.revision,
        "paths": selected,
        "findings": findings,
        "maintenance": maintenance,
        "verdict": "REVIEW_REQUIRED" if findings else "NO_STATIC_FINDINGS",
    }
    result = body | {"assessment_digest": digest_object("engineering.compatibility", body)}
    validate(result, "v1/engineering/compatibility.schema.json")
    return result
