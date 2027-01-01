"""Generate a wholly invented technical-review fixture with a checked figure table."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import oc_testing
from factcheck.study import fact, policy, source
from oc.core.canonical import digest_bytes, pretty
from oc.factcheck.plan import read_plan

FOLDER = oc_testing.FIXTURES / "factcheck-dossier"
ARTICLE = b"""---
title: A synthetic study
---

## Abstract

We measured median latency of 41.25 ms.[^result]

## Methods

We used an invented instrument. \\(n\\) denotes the run count.

## Results

The measured median latency was 41.25 ms.[^result]

| Series | Median (ms) |
| --- | --- |
| First | 41.25 |
| Second | 55.5 |
{: #medians}

<figure id="latency">
<img src="/fig.svg" alt="Medians">
<figcaption>Medians by series.</figcaption>
</figure>

Table #medians supplies the values for Figure #latency.

## Limitations

The instrument was synthetic.

[^result]: [Invented source](https://example.org/invented).
"""
CHART: dict[str, Any] = {
    "mark": "bar", "scale": "linear", "measure": "value", "ticks": ["0", "30", "60"],
    "values": ["41.25", "55.5"], "denominators": [],
}  # fmt: skip


def files(article: bytes = ARTICLE, **chart_changes: Any) -> dict[str, bytes]:
    chart = pretty({"chart": CHART | chart_changes, "median": "41.25"}).encode()
    pinned = source("results.json", chart)
    sample = fact("median", source=pinned, pointer="/median", effect=None, quantifier=None,
                  population=[], assumptions=[])  # fmt: skip
    items = read_plan(article)
    abstract = next(i for i in items if i.text.startswith("We measured"))
    result = next(i for i in items if i.text.startswith("The measured"))
    document = {
        "schema_version": "1.0", "article": digest_bytes(article), "article_type": "experiment",
        "symbols": [{"symbol": "n", "meaning": "the run count"}],
        "bindings": [{"abstract": abstract.item_id, "result": result.item_id, "fact": sample}],
        "charts": [{"asset": "fig.svg", "table": "medians", "column": 2, "source": pinned,
                    "pointer": "/chart"}],
    }  # fmt: skip
    rights = policy()
    rights["rules"] = [rights["rules"][0] | {"source_id": "results"}]
    return {"article.md": article, "results.json": chart, "request.json": pretty(document).encode(),
            "policy.json": pretty(rights).encode()}  # fmt: skip


if __name__ == "__main__":
    oc_testing.write_tree(FOLDER, files())
