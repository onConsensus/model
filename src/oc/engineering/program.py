"""Static declarations, call candidates and maintenance leads at one revision."""

from __future__ import annotations

import ast
from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping
from typing import Any

from oc.core.canonical import digest_object
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.engineering.impact import Graph, edge_dict
from oc.engineering.scan import OPAQUE, StaticIndex

Function = ast.FunctionDef | ast.AsyncFunctionDef


def _functions(nodes: list[ast.stmt], scope: str = "") -> Iterator[tuple[str, Function]]:
    for node in nodes:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            name = scope + node.name
            yield name, node
            yield from _functions(node.body, name + ".")
        elif isinstance(node, ast.ClassDef):
            yield from _functions(node.body, scope + node.name + ".")


def _body(node: Function) -> str:
    statements = node.body
    if ast.get_docstring(node) is not None:
        statements = statements[1:]
    return digest_object("engineering_function_body", [ast.dump(row) for row in statements])


def _python_calls(
    path: str,
    tree: ast.Module,
    functions: list[tuple[str, Function]],
    incoming: Mapping[int, set[str]],
    definitions: dict[str, set[str]],
) -> tuple[list[dict[str, Any]], int]:
    imported: dict[str, set[tuple[str, str | None]]] = defaultdict(set)
    for node in tree.body:
        if not isinstance(node, ast.Import | ast.ImportFrom):
            continue
        targets = incoming.get(node.lineno, set())
        if len(targets) != 1:
            continue
        target = next(iter(targets))
        for alias in node.names:
            if isinstance(node, ast.ImportFrom):
                imported[alias.asname or alias.name].add((target, alias.name))
            elif alias.asname or "." not in alias.name:
                imported[alias.asname or alias.name].add((target, None))
    found, unresolved = [], 0
    declarations = set(name for name, _ in functions if "." not in name)
    for name, node in functions:
        shadowed = {
            item.id
            for item in ast.walk(node)
            if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Store | ast.Del)
        }
        shadowed.update(item.arg for item in ast.walk(node.args) if isinstance(item, ast.arg))
        for call in _calls(node):
            subject = call.func
            key, member = None, None
            if isinstance(subject, ast.Name):
                key = subject.id
            elif isinstance(subject, ast.Attribute) and isinstance(subject.value, ast.Name):
                key, member = subject.value.id, subject.attr
            choices = set()
            if key is not None and key not in shadowed:
                if member is None and key in declarations:
                    choices.add((path, key))
                for target, imported_name in imported.get(key, ()):
                    selected = (
                        member
                        if imported_name is None
                        else imported_name
                        if member is None
                        else None
                    )
                    if selected is not None and selected in definitions.get(target, ()):
                        choices.add((target, selected))
            if len(choices) == 1:
                target, symbol = next(iter(choices))
                found.append(
                    {
                        "path": path,
                        "caller": name,
                        "line": call.lineno,
                        "target_path": target,
                        "target_symbol": symbol,
                        "basis": "STATIC_CANDIDATE",
                    }
                )
            else:
                unresolved += 1
    return found, unresolved


def _calls(function: Function) -> Iterator[ast.Call]:
    pending: list[ast.AST] = list(reversed(function.body))
    while pending:
        node = pending.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Lambda):
            continue
        if isinstance(node, ast.Call):
            yield node
        pending.extend(reversed(list(ast.iter_child_nodes(node))))


def program_graph(index: StaticIndex) -> dict[str, Any]:
    """Inventory static symbols, exact file edges and conservative Python call candidates."""
    graph = Graph(index)
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    parsed: dict[str, ast.Module] = {}
    symbol_index: dict[str, set[str]] = defaultdict(set)
    possible_unread, duplicates = set(index.unscanned), []
    for path in sorted(graph.kinds):
        if not path.endswith(".py") or path.startswith(OPAQUE) or path in possible_unread:
            continue
        try:
            parsed[path] = ast.parse(index.read(path))
        except (OcError, SyntaxError, ValueError, RecursionError):
            possible_unread.add(path)
    for path, tree in parsed.items():
        symbol_index[path] = {name for name, _ in _functions(tree.body) if "." not in name} | {
            node.name for node in tree.body if isinstance(node, ast.ClassDef)
        }
    # Retain exact source lines and do not infer runtime dispatch from these edges.
    links: dict[str, dict[int, set[str]]] = defaultdict(lambda: defaultdict(set))
    for edge in graph.edges:
        if edge.relation == "imports" and edge.resolved:
            links[edge.source][edge.line].add(edge.target)
    calls, unknown_calls = [], 0
    leads = []
    references = Counter(
        node.id if isinstance(node, ast.Name) else node.attr
        for tree in parsed.values()
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        or isinstance(node, ast.Name)
        and isinstance(node.ctx, ast.Load)
    )
    for path, tree in parsed.items():
        functions = list(_functions(tree.body))
        edges, extra = _python_calls(path, tree, functions, links[path], symbol_index)
        calls.extend(edges)
        unknown_calls += extra
        dynamic = any(
            isinstance(item, ast.Name) and item.id in {"getattr", "globals", "eval", "exec"}
            for item in ast.walk(tree)
        )
        for name, node in functions:
            if (
                name.startswith("_")
                and not name.startswith("__")
                and "." not in name
                and not references[name]
                and not dynamic
                and not node.decorator_list
            ):
                leads.append(
                    {
                        "path": path,
                        "line": node.lineno,
                        "symbol": name,
                        "code": "ENGINEERING_POSSIBLY_UNUSED",
                        "priority": "LOW",
                    }
                )
            if len(node.body) >= 3 and graph.kinds[path] != "test":
                groups[_body(node)].append({"path": path, "line": node.lineno, "symbol": name})
    for digest, candidates in sorted(groups.items()):
        if len(candidates) > 1:
            duplicates.append({"body_digest": digest, "declarations": candidates})
    # Token-only language adapters are kept distinct from AST-derived locations.
    declarations = [
        {
            "path": sym.path,
            "symbol": sym.name,
            "line": sym.line,
            "end_line": sym.end_line,
            "kind": sym.kind,
            "basis": "PYTHON_AST" if sym.path.endswith(".py") else "STATIC_PATTERN",
        }
        for sym in index.symbols()
    ]
    eligible = {
        path for path, names in symbol_index.items() if names and graph.kinds[path] == "script"
    }
    tested = {
        file
        for file in eligible
        if any(
            edge.resolved
            and edge.target == file
            and graph.kinds.get(edge.source) == "test"
            and edge.source.rsplit("/", 1)[-1].startswith("test_")
            for edge in graph.users(file)
        )
    }
    for path in sorted(eligible - tested):
        leads.append(
            {
                "path": path,
                "line": 1,
                "symbol": None,
                "code": "ENGINEERING_NO_TEST_FOUND",
                "priority": "MEDIUM" if graph.users(path) else "LOW",
            }
        )
    leads.extend(
        {
            "path": edge.source,
            "line": edge.line,
            "symbol": edge.target,
            "code": "ENGINEERING_CORE_DEPENDS_ON_AREA",
            "priority": "HIGH",
        }
        for edge in graph.edges
        if edge.resolved
        and edge.relation == "imports"
        and edge.source.startswith("src/oc/core/")
        and edge.target.startswith("src/oc/")
        and not edge.target.startswith("src/oc/core/")
    )
    body = {
        "schema_version": "1.0",
        "revision": index.revision,
        "declarations": declarations,
        "references": [edge_dict(edge) for edge in graph.edges],
        "call_candidates": sorted(
            calls, key=lambda item: (item["path"], item["line"], item["caller"])
        ),
        "unresolved_python_calls": unknown_calls,
        "unscanned": sorted(possible_unread),
        "test_mapping": {
            "mapped_python_files": len(tested),
            "parsed_python_files": len(symbol_index),
            "eligible_python_files": len(eligible),
        },
        "maintenance_leads": sorted(
            leads, key=lambda item: (item["path"], item["line"], item["code"])
        ),
        "duplicate_bodies": duplicates,
    }
    report = body | {"graph_digest": digest_object("engineering.program_graph", body)}
    validate(report, "v1/engineering/program_graph.schema.json")
    return report
