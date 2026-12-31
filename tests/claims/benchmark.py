"""Offline synthetic chain benchmark. No checker, model or scientific study runs."""

from __future__ import annotations

import argparse
from time import perf_counter_ns

from claims.graphs import AS_OF, CLAIM_ID, reader, reviewed, supported
from oc.claims.budget import Limits
from oc.core.canonical import pretty


def measure(*, timing: bool = False):
    results = []
    for depth in (4, 16, 32):
        graph = supported()
        root = CLAIM_ID
        for index in range(depth):
            name = f"synthetic-{index}"
            graph.claim(name).link(name, "derived_from", root)
            root = name
        view = reader(graph, reviewed(graph))
        expected = view.trace(root, AS_OF, explain=True)
        for key, distance in (("run-a", depth + 1), ("run-b", depth + 2)):
            row = next(
                item
                for item in expected["reasoning"]["paths"]
                if item["digest"] == graph.digests[key]
            )
            if row["depth"] != distance:
                raise AssertionError("incorrect path depth")
        denied = view.trace(root, AS_OF, explain=True, limits=Limits(max_depth=depth - 1))
        if denied["status"] != "NO_DECISION" or denied["gaps"] != ["CLAIMS_TRAVERSAL_LIMIT"]:
            raise AssertionError("limited chain was not refused")
        running = []
        for _ in range(25 if timing else 1):
            start = perf_counter_ns()
            answer = view.trace(root, AS_OF, explain=True)
            running.append(perf_counter_ns() - start)
            if answer != expected:
                raise AssertionError("claim trace did not replay")
        row = {
            "dependency_hops": depth,
            "projected_vertices": len(expected["reasoning"]["nodes"]),
            "projected_edges": len(expected["reasoning"]["edges"]),
            "trace_digest": expected["trace_digest"],
            "budget_refusal": denied["gaps"][0],
        }
        if timing:
            ordered = sorted(running)
            row["median_us"] = ordered[12] // 1000
            row["p95_us"] = ordered[23] // 1000
        results.append(row)
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timing", action="store_true")
    print(pretty(measure(timing=parser.parse_args().timing)))
