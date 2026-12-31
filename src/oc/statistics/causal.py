"""Check a declared backdoor adjustment in an explicitly bounded causal DAG."""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from itertools import combinations
from typing import Any

from oc.core.errors import OcError
from oc.manifest.findings import Findings
from oc.statistics.reasons import StatisticsReason as R
from oc.statistics.synthetic import Calculation


def _reach(graph: Mapping[str, set[str]], start: set[str]) -> set[str]:
    seen, queue = set(start), deque(sorted(start))
    while queue:
        novel = graph[queue.popleft()] - seen
        seen.update(novel)
        queue.extend(sorted(novel))
    return seen


def _acyclic(children: Mapping[str, set[str]], parents: Mapping[str, set[str]]) -> bool:
    degree = {node: len(above) for node, above in parents.items()}
    ready = deque(node for node, count in degree.items() if count == 0)
    visited = 0
    while ready:
        visited += 1
        for child in children[ready.popleft()]:
            degree[child] -= 1
            if not degree[child]:
                ready.append(child)
    return visited == len(parents)


def _path(graph: Mapping[str, set[str]], start: str, end: str) -> list[str]:
    previous: dict[str, str | None] = {start: None}
    queue = deque([start])
    while queue and end not in previous:
        node = queue.popleft()
        for neighbour in sorted(graph[node] - previous.keys()):
            previous[neighbour] = node
            queue.append(neighbour)
    current: str | None = end if end in previous else None
    path = []
    while current is not None:
        path.append(current)
        current = previous[current]
    return path[::-1]


def _moral_path(parents: Mapping[str, set[str]], a: str, b: str, given: set[str]) -> list[str]:
    # In the backdoor graph, d-separation is ordinary separation in the
    # moralized ancestral graph after removing the conditioning vertices.
    selected = _reach(parents, {a, b} | given)
    graph: dict[str, set[str]] = {node: set() for node in selected}
    for child in sorted(selected):
        above = sorted(parents[child])
        edges = [(child, parent) for parent in above]
        edges.extend(combinations(above, 2))
        for u, v in edges:
            if not ({u, v} & given):
                graph[u].add(v)
                graph[v].add(u)
    return _path(graph, a, b)


def _identify(case: Mapping[str, Any], f: Findings) -> dict[str, Any]:
    nodes = {node["id"]: node["observed"] for node in case["nodes"]}
    treatment, outcome = case["treatment"], case["outcome"]
    given = set(case["adjust"])
    if len(nodes) != len(case["nodes"]) or len(given) != len(case["adjust"]):
        raise OcError(R.STATISTICS_DATA_INVALID, "duplicated DAG vertex or adjustment")
    if treatment == outcome or given & {treatment, outcome}:
        raise OcError(
            R.STATISTICS_DATA_INVALID, "treatment, outcome and adjustment must be disjoint"
        )
    if ({treatment, outcome} | given) - nodes.keys():
        raise OcError(R.STATISTICS_DATA_INVALID, "DAG claim refers to an unknown vertex")
    if not all(nodes[node] for node in {treatment, outcome} | given):
        raise OcError(
            R.STATISTICS_DATA_INVALID, "a latent vertex cannot supply observed adjustment"
        )

    children: dict[str, set[str]] = {node: set() for node in nodes}
    parents: dict[str, set[str]] = {node: set() for node in nodes}
    for edge in case["edges"]:
        source, target = edge["source"], edge["target"]
        if source not in nodes or target not in nodes or target in children[source]:
            raise OcError(R.STATISTICS_DATA_INVALID, "unknown vertex or duplicated DAG edge")
        children[source].add(target)
        parents[target].add(source)
    if not _acyclic(children, parents):
        raise OcError(R.STATISTICS_DATA_INVALID, "causal graph contains a directed cycle")

    descendants = _reach(children, {treatment}) & given
    backdoor = {node: above - {treatment} for node, above in parents.items()}
    path = _moral_path(backdoor, treatment, outcome, given)
    if descendants:
        f.fail("backdoor", R.STATISTICS_CAUSAL_UNSUPPORTED, "post-treatment adjustment")
    if path:
        f.fail("backdoor", R.STATISTICS_CONFOUNDED, "open backdoor path")
    f.settle("backdoor")

    assumptions = case["assumptions"]
    for name in ("consistency", "positivity", "graph_adequacy"):
        if assumptions[name] == "violated":
            f.fail("identification", R.STATISTICS_CAUSAL_UNSUPPORTED, name)
        elif assumptions[name] == "unknown":
            f.unknown("identification", R.STATISTICS_IDENTIFICATION_UNRESOLVED, name)
    if assumptions["selection"] == "present":
        f.fail("selection", R.STATISTICS_SELECTION_BIAS, "selection")
    elif assumptions["selection"] == "unknown":
        f.unknown("selection", R.STATISTICS_SELECTION_UNSETTLED, "selection")
    f.settle("identification")
    f.settle("selection")
    status = {
        "PASS": "IDENTIFIED_UNDER_ASSUMPTIONS",
        "FAIL": "ADJUSTMENT_UNSUPPORTED",
        "UNKNOWN": "NO_DECISION",
    }[f.verdict.value]
    return {
        "identification": status,
        "adjustment": sorted(given),
        "post_treatment_adjustment": sorted(descendants),
        "open_path_in_moralized_backdoor_graph": path,
        "target_population": case["target_population"],
        "assumptions": dict(assumptions),
    }


IDENTIFICATION: Calculation = (
    _identify,
    "Total effect in the declared finite DAG and population under the stated assumptions.",
    (
        "A failed backdoor adjustment leaves other identification strategies open.",
        "The path is in the moralized ancestral graph. Its edges need not be direct causal links.",
        "Consistency, overlap, graph adequacy and selection assumptions require evidence.",
    ),
)
