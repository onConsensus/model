"""Time local reports over the committed synthetic operations fixture."""

from __future__ import annotations

import argparse
from time import perf_counter_ns

from oc.core.canonical import load_file, pretty
from oc.evaluation.stats import percentile
from oc.operations.metrics import summarize
from oc.operations.telemetry import EventLog
from operations.bundles import ROOT


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=25)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    log = EventLog(ROOT / "events.jsonl")
    limits = load_file(ROOT / "limits.json")
    expected = load_file(ROOT / "summary.json")
    samples = []
    for _ in range(args.repeats):
        started = perf_counter_ns()
        events, complete = log.read()
        report = summarize(events, limits, log_complete=complete)
        samples.append(perf_counter_ns() - started)
        if report != expected:
            raise RuntimeError("synthetic summary changed")
    p50_ns = percentile(samples, 50)
    if p50_ns is None:
        raise RuntimeError("no synthetic latency samples")
    print(pretty({
        "synthetic": True,
        "attempts": expected["overall"]["attempts"],
        "repeats": args.repeats,
        "p50_us": p50_ns // 1000,
        "summary_digest": expected["summary_digest"],
    }), end="")  # fmt: skip


if __name__ == "__main__":
    main()
