"""Finite transition-system checks with exact prefix and lasso witnesses."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import check_version
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.formal.finite_graph import Graph, path_to
from oc.formal.reasons import FormalReason as Code


def _merge_paths(
    graph: Graph,
    start: str,
    excluded: frozenset[str],
    found: dict[str, list[str]],
) -> None:
    parents = graph.parents(start, excluded)
    for state in parents:
        path = path_to(parents, state)
        before = found.get(state)
        if before is None or (len(path), path) < (len(before), before):
            found[state] = path


def _shortest(paths: Mapping[str, list[str]], targets: frozenset[str]) -> list[str]:
    return min(
        (p for node, p in paths.items() if node in targets), key=lambda p: (len(p), p), default=[]
    )


def _lasso(
    graph: Graph,
    paths: Mapping[str, list[str]],
    excluded: frozenset[str],
) -> dict[str, Any] | None:
    best: tuple[int, list[str], list[str]] | None = None
    for node, prefix in paths.items():
        for peer in graph.edges[node]:
            if peer in excluded:
                continue
            tail = graph.path(peer, node, excluded)
            if tail:
                cycle = [node, *tail]
                candidate = (len(prefix) + len(cycle) - 2, prefix, cycle)
                if best is None or candidate < best:
                    best = candidate
    if best is None:
        return None
    _, prefix, cycle = best
    return {
        "states": [*prefix, *cycle[1:]],
        "loop_from": len(prefix) - 1,
        "model": "infinite path in the declared finite state graph",
    }


def check_temporal(case: Any) -> dict[str, Any]:
    check_version(case)
    validate(case, "v1/formal/transition_case.schema.json")
    original = Graph.from_record(case["states"], case["edges"])
    nodes = original.nodes
    initial, marked = case["initial"], frozenset(case["holds_at"])
    if not (frozenset(initial) | marked) <= nodes:
        raise OcError(Code.FORMAL_REFERENCE_UNKNOWN, "a temporal input names an unknown state")
    deadlocks = sorted(node for node, peers in original.edges.items() if not peers)
    edges = list(case["edges"]) + [[node, node] for node in deadlocks]
    graph = Graph.from_record(case["states"], edges)
    prop = case["property"]
    reachable: dict[str, list[str]] = {}
    for start in sorted(initial):
        _merge_paths(graph, start, frozenset(), reachable)
    witness: dict[str, Any] | None = None
    positive: list[str] = []
    if prop == "INVARIANT":
        trace = _shortest(reachable, nodes - marked)
        holds = not trace
        if trace:
            witness = {"states": trace, "loop_from": None, "model": "reachable invariant violation"}
    elif prop == "REACHABLE":
        positive = _shortest(reachable, marked)
        holds = bool(positive)
    else:
        avoiding: dict[str, list[str]] = {}
        for start in sorted(initial):
            _merge_paths(graph, start, marked, avoiding)
        witness = _lasso(graph, avoiding, marked)
        holds = witness is None
    return {
        "schema_version": "1.0",
        "case_digest": digest_object("formal.transition_case", case),
        "status": "HOLDS_IN_MODEL" if holds else "VIOLATED_IN_MODEL",
        "standing": "CHECKED_INSTANCE",
        "property": prop,
        "counterexample": witness,
        "positive_path": positive,
        "reachable_states": sorted(reachable),
        "stuttering_added": deadlocks,
        "scope": {
            "states": len(nodes),
            "edges": len(edges),
            "initial": sorted(initial),
            "fairness": "NONE",
            "deadlock_semantics": "STUTTER",
        },
    }
