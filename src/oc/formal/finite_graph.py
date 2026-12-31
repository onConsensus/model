"""Explicit, directed, finite graphs and reproducible path witnesses."""

from __future__ import annotations

from collections import deque
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from oc.core.errors import OcError
from oc.formal.reasons import FormalReason as Code


@dataclass(frozen=True, slots=True)
class Graph:
    edges: Mapping[str, tuple[str, ...]]

    @classmethod
    def from_record(cls, nodes: list[str], edges: list[list[str]]) -> Graph:
        names = set(nodes)
        adjacency: dict[str, list[str]] = {node: [] for node in sorted(nodes)}
        for left, right in edges:
            if left not in names or right not in names:
                raise OcError(Code.FORMAL_REFERENCE_UNKNOWN, "an edge names an unknown node")
            adjacency[left].append(right)
        return cls(
            MappingProxyType({node: tuple(sorted(nexts)) for node, nexts in adjacency.items()})
        )

    @property
    def nodes(self) -> frozenset[str]:
        return frozenset(self.edges)

    def check_node(self, node: str) -> None:
        if node not in self.edges:
            raise OcError(Code.FORMAL_REFERENCE_UNKNOWN, "term is outside the graph")

    def record(self) -> dict[str, Any]:
        return {
            "nodes": list(self.edges),
            "edges": [[node, other] for node, nexts in self.edges.items() for other in nexts],
        }

    def parents(
        self,
        start: str,
        excluded: Collection[str] = (),
    ) -> dict[str, str | None]:
        """Breadth-first search with declared lexicographic tie order."""
        self.check_node(start)
        if start in excluded:
            return {}
        seen: dict[str, str | None] = {start: None}
        queue = deque([start])
        while queue:
            node = queue.popleft()
            for peer in self.edges[node]:
                if peer not in seen and peer not in excluded:
                    seen[peer] = node
                    queue.append(peer)
        return seen

    def path(self, start: str, goal: str, excluded: Collection[str] = ()) -> list[str]:
        self.check_node(goal)
        seen = self.parents(start, excluded)
        return path_to(seen, goal)


def path_to(parents: Mapping[str, str | None], goal: str) -> list[str]:
    if goal not in parents:
        return []
    path = []
    node: str | None = goal
    while node is not None:
        path.append(node)
        node = parents[node]
    return list(reversed(path))
