"""Typed evidence paths and scope-sensitive comparison of recorded claim views."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Mapping
from typing import Any

from oc.claims.budget import Budget


class EvidenceChain:
    """A graph projection with one deterministic shortest path per visible vertex."""

    def __init__(self, budget: Budget) -> None:
        self.budget = budget
        self.nodes: dict[str, dict[str, Any]] = {}
        self.edges: set[tuple[str, str, str]] = set()

    def node(self, digest: str, kind: str, **fields: Any) -> None:
        self.budget.tick()
        self.nodes.setdefault(digest, {"digest": digest, "kind": kind, **fields})

    def edge(self, origin: str, relation: str, destination: str) -> None:
        self.budget.tick()
        self.edges.add((origin, relation, destination))

    def report(self, root: str) -> dict[str, Any]:
        outgoing: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for start, relation, end in sorted(self.edges):
            outgoing[start].append((end, relation))
        # Parents encode the paths without enumerating exponentially many DAG routes.
        paths: dict[str, dict[str, Any]] = {root: {"digest": root, "depth": 0}}
        queue = deque([root])
        while queue:
            node = queue.popleft()
            for end, relation in outgoing[node]:
                self.budget.tick()
                if end in paths:
                    continue
                paths[end] = {
                    "digest": end,
                    "via": node,
                    "relation": relation,
                    "depth": paths[node]["depth"] + 1,
                }
                queue.append(end)
        return {
            "root": root,
            "nodes": [self.nodes[key] for key in paths],
            "edges": [
                {"from": a, "relation": kind, "to": b}
                for a, kind, b in sorted(self.edges)
                if a in paths and b in paths
            ],
            "paths": list(paths.values()),
        }


def compare(left: Mapping[str, Any], right: Mapping[str, Any], budget: Budget) -> dict[str, Any]:
    """Compare exact statements only inside the same declared scientific scope."""
    a, b = left["claim"], right["claim"]
    result: dict[str, Any] = {
        "other_as_of": right["as_of"],
        "other_revision_digest": right["revision_digest"] if b is not None else None,
        "status": "UNRESOLVED",
        "scope_differences": [],
        "assumption_changes": [],
    }
    if a is None or b is None:
        return result

    def assumptions(claim: Mapping[str, Any]) -> dict[str, tuple[str, str]]:
        found = {}
        for record in claim["assumptions"]:
            budget.tick()
            found[record["assumption_id"]] = (record["statement"], record["state"])
        return found

    first, second = assumptions(a), assumptions(b)
    changes = []
    for key in sorted(first.keys() | second.keys()):
        budget.tick()
        if first.get(key) == second.get(key):
            continue
        if key not in first:
            change = "added"
        elif key not in second:
            change = "removed"
        elif first[key][0] != second[key][0]:
            change = "reworded"
        else:
            change = "evaluation_changed"
        changes.append({"assumption_id": key, "change": change})
    fields = ("subject", "predicate", "qualifier", "population_id", "setting", "denominator")
    differences = [key for key in fields if a[key] != b[key]]
    differences.extend(
        f"object.{key}" for key in ("type", "unit") if a["object"][key] != b["object"][key]
    )
    if changes:
        differences.append("assumptions")

    result.update(scope_differences=differences, assumption_changes=changes)
    if differences:
        result["status"] = "DIFFERENT_SCOPE"
    elif (
        left["outcome"] in ("disputed", "retracted")
        or right["outcome"] in ("disputed", "retracted")
        or left["withheld"]
        or right["withheld"]
    ):
        result["status"] = "UNRESOLVED"
    elif a["object"]["value"] == b["object"]["value"]:
        result["status"] = "SAME_RECORDED_CONCLUSION"
    else:
        result["status"] = "DIFFERENT_RECORDED_CONCLUSION"
    return result
