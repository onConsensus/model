"""An invented study, its article and the evidence behind each statement.

Run `python tests/factcheck/study.py` to rewrite the fixtures.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import oc_testing
from oc.core.canonical import digest_bytes, pretty

FOLDER = oc_testing.FIXTURES / "factcheck"
AS_OF = "2026-03-01T00:00:00Z"

RESULT = b"""{"tide": {"median_ms": 41.25, "finished": 38, "started": 40},
 "lock": {"median_ms": 55.5, "finished": 40, "started": 40}}
"""
FIGURE = b"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 60">
  <text x="1" y="1">Latency (ms)</text>
  <text x="50" y="59">Servers</text>
  <text x="80" y="9">Tidewheel</text>
  <text x="80" y="19"><tspan>Locking</tspan></text>
</svg>
"""
ARTICLE = """\
---
title: "An invented study"
---

We ran both protocols on four servers under partial synchrony. Two Tidewheel runs
did not finish.

In most runs, Tidewheel had a lower median latency of 41 ms on four
servers. That covers 38 of 40 runs on four servers.

| Protocol | Median (ms) | Finished runs |
|---|---|---|
| Tidewheel | 41.3 | 38 of 40 |
| Locking | 55.5 | 40 of 40 |
{: data-result-table="tide:latency"}

<figure>
<img src="/images/latency.svg" alt="Latency by protocol">
<figcaption>Median latency on four servers. Tidewheel took 41.25 ms.</figcaption>
</figure>
"""


def source(name: str, data: bytes) -> dict[str, str]:
    return {
        "source_id": name.split(".")[0], "project": "onconsensus", "kind": "repository_file",
        "repository": "onConsensus/synthetic", "revision": "fixture:study-1", "path": name,
        "digest": digest_bytes(data), "sensitivity": "public",
    }  # fmt: skip


def fact(name: str, **changes: Any) -> dict[str, Any]:
    return {
        "fact_id": name, "source": source("result.json", RESULT), "pointer": "/tide/median_ms",
        "denominator_pointer": None, "place": None, "value": "41.25", "unit": "ms",
        "denominator": None, "statistic": "median", "quantifier": "most", "effect": "comparison",
        "missing_cases": None, "population": ["four servers"],
        "assumptions": ["partial synchrony"], "contradicts": [], "assessment": None,
    } | changes  # fmt: skip


def finished(name: str, protocol: str, value: str) -> dict[str, Any]:
    return fact(name, pointer=f"/{protocol}/finished", value=value, unit="runs", statistic=None,
                denominator="40", denominator_pointer=f"/{protocol}/started",
                missing_cases=40 - int(value))  # fmt: skip


FACTS = [
    fact("tide-median"),
    fact("lock-median", pointer="/lock/median_ms", value="55.5"),
    finished("tide-finished", "tide", "38"),
    finished("lock-finished", "lock", "40"),
]


def bind(kind: str, name: str, *facts: str) -> dict[str, Any]:
    return {"anchor": {"kind": kind, "name": name}, "reviewed_digest": None, "facts": list(facts)}


SENTENCE = "Tidewheel had a lower"
BINDINGS = [
    bind("sentence", SENTENCE, "tide-median"),
    bind("sentence", "That covers", "tide-finished"),
    bind("table_cell", "tide:latency/1/2", "tide-median"),
    bind("table_cell", "tide:latency/1/3", "tide-finished"),
    bind("table_cell", "tide:latency/2/2", "lock-median"),
    bind("table_cell", "tide:latency/2/3", "lock-finished"),
    bind("caption", "images/latency.svg", "tide-median"),
]


def evidence(**changes: Any) -> dict[str, Any]:
    return {
        "schema_version": "1.0", "facts": FACTS, "bindings": BINDINGS,
        "figures": [{
            "name": "images/latency.svg", "source": source("latency.svg", FIGURE),
            "data_table": "tide:latency", "legend": ["Tidewheel", "Locking"],
            "axes": [{"label": "Latency", "unit": "ms"}, {"label": "Servers", "unit": None}],
        }],
    } | changes  # fmt: skip


def policy() -> dict[str, Any]:
    return {"schema_version": "1.0", "project": "onconsensus", "rules": [
        {"source_id": name, "action": "retrieve_local", "result": "ALLOW",
         "expires": "2027-01-01T00:00:00Z"} for name in ("result", "latency")]}  # fmt: skip


def files() -> dict[str, bytes]:
    return {
        "article.md": ARTICLE.encode(), "evidence.json": pretty(evidence()).encode(),
        "latency.svg": FIGURE, "policy.json": pretty(policy()).encode(), "result.json": RESULT,
    }  # fmt: skip


if __name__ == "__main__":
    oc_testing.write_tree(FOLDER, files())
