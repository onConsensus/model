"""Reproducible, offline development workloads using invented content only."""

from __future__ import annotations

import argparse
import cProfile
import platform
import resource
import tempfile
import tracemalloc
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from time import perf_counter_ns, process_time_ns
from typing import Any

from claims import graphs
from index.repository import Repository
from oc.claims.graph import ClaimLog
from oc.core.canonical import canonical_bytes, digest_object, load_file, pretty
from oc.core.contracts import Task
from oc.core.explain import TOOL, explain
from oc.core.offline import DirectoryResolver, RecordClaims, SnapshotPolicy
from oc.operations import metrics
from oc.operations.telemetry import EventLog
from oc.retrieval.store import Store
from oc_testing import FIXTURES, Case
from operations.bundles import event, limits
from retrieval.libraries import Library

WORKLOADS = ("site_index", "lexical_retrieval", "claim_graph", "claim_orchestration", "telemetry")


def _median(values: list[int]) -> int:
    ordered = sorted(values)
    middle = len(ordered) // 2
    return (ordered[middle] + ordered[~middle]) // 2


def _bytes(root: Path) -> int:
    return sum(path.stat().st_size for path in root.rglob("*") if path.is_file())


@contextmanager
def prepare(
    name: str,
    size: int,
    root: Path,
) -> Iterator[tuple[Callable[[], object], Callable[[], int]]]:
    """Build fixture data outside the measured operation."""
    if name == "site_index":
        case = Case()
        try:
            pages = {
                f"_posts/2026-01-01-synthetic-{i}.md": (
                    f"---\ntitle: Synthetic page {i}\nlayout: post\n---\nInvented notes.\n"
                )
                for i in range(size)
            }
            repository = Repository(case, {"_layouts/post.html": "{{ content }}\n"} | pages)

            def index() -> object:
                report = repository.index()
                pages = len(report.collection("posts"))
                if pages != size:
                    raise RuntimeError("synthetic site inventory is incomplete")
                return {"pages": pages, "revision": report.revision, "digest": report.digest}

            yield index, lambda: _bytes(repository.root / ".git")
        finally:
            case.doCleanups()
    elif name == "lexical_retrieval":
        folder = root / "index"
        folder.mkdir(mode=0o700)
        library = Library(Store(folder))
        try:
            for i in range(size):
                library.add(f"synthetic-{i}", f"An invented quorum record tag{i:03d}.\n".encode())
            task = Task.from_dict(library.task_document(), known_tools={"retrieve"})
            retriever = library.retriever()
            query = f"tag{size - 1:03d}"

            def retrieve() -> object:
                hits = retriever.find(task, query, 3).result.hits
                matched = [item.source.source_id for item in hits]
                if matched != [f"synthetic-{size - 1}"]:
                    raise RuntimeError("the synthetic retrieval control did not match")
                return matched

            yield retrieve, lambda: _bytes(folder)
        finally:
            library.store.close()
    elif name == "claim_graph":
        graph = graphs.Graph().claim()
        for i in range(size):
            label = f"synthetic-{i}"
            graph.evidence(label).link(label, "supports", graphs.CLAIM_ID)
        document = graph.document

        def replay() -> object:
            log = ClaimLog(document)
            node = log.current(graphs.CLAIM_ID, graphs.AS_OF)
            edges = log.into(node, graphs.AS_OF, "supports")
            if len(edges) != size:
                raise RuntimeError("synthetic evidence graph lost links")
            return {"claim": node.digest, "edges": len(edges)}

        yield replay, lambda: len(canonical_bytes(document))
    elif name == "claim_orchestration":
        bundle = FIXTURES / "core/supported"

        def orchestrate() -> object:
            result = []
            for _ in range(size):
                task = Task.from_dict(load_file(bundle / "task.json"), known_tools={TOOL})
                receipt = explain(
                    task,
                    DirectoryResolver(bundle),
                    SnapshotPolicy.load(bundle / "policy.json"),
                    lambda reader, task=task: RecordClaims(task, reader),
                )
                if receipt.status.value != "ANSWERED":
                    raise RuntimeError("synthetic claim orchestration stopped")
                result.append(receipt.to_dict()["receipt_digest"])
            return result

        yield orchestrate, lambda: _bytes(bundle)
    elif name == "telemetry":
        log_path = root / "events.jsonl"
        with log_path.open("wb") as stream:
            for i in range(size):
                stream.write(canonical_bytes(event(f"synthetic-{i}")) + b"\n")
        log, policy = EventLog(log_path), limits()

        def report() -> object:
            summarize_log = getattr(metrics, "summarize_log", None)
            if summarize_log is not None:
                return summarize_log(log, policy)["summary_digest"]
            events, complete = log.read()
            return metrics.summarize(events, policy, log_complete=complete)["summary_digest"]

        yield report, lambda: log_path.stat().st_size
    else:
        raise ValueError("unknown synthetic workload")


def _child_ns() -> int:
    stats = resource.getrusage(resource.RUSAGE_CHILDREN)
    return int(1e9 * (stats.ru_utime + stats.ru_stime))


def measure(
    name: str,
    size: int,
    repeats: int,
    temp_root: Path | None,
    profile: bool,
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(dir=temp_root) as folder:
        with prepare(name, size, Path(folder)) as (run, storage):
            expected = run()
            wall, cpu = [], []
            for _ in range(repeats):
                cpu_start, wall_start = process_time_ns() + _child_ns(), perf_counter_ns()
                obtained = run()
                wall.append(perf_counter_ns() - wall_start)
                cpu.append(process_time_ns() + _child_ns() - cpu_start)
                if obtained != expected:
                    raise RuntimeError("benchmark output changed on replay")
            tracemalloc.start()
            try:
                if run() != expected:
                    raise RuntimeError("memory sample changed the result")
                _, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
            hotspots = []
            if profile:
                profiler = cProfile.Profile()
                if profiler.runcall(run) != expected:
                    raise RuntimeError("profiling changed the result")
                hottest = sorted(profiler.getstats(), key=lambda item: -item.inlinetime)
                for item in hottest[:5]:
                    code = item.code
                    label = (
                        code
                        if isinstance(code, str)
                        else f"{Path(code.co_filename).name}:{code.co_name}"
                    )
                    hotspots.append({"call": label, "self_us": int(item.inlinetime * 1e6)})
            return {
                "workload": name, "units": size,
                "median_wall_us": _median(wall) // 1000,
                "median_cpu_us": _median(cpu) // 1000,
                "peak_python_bytes": peak, "fixture_storage_bytes": storage(),
                "output_digest": digest_object("operations.scalability.output", expected),
                "hotspots": hotspots,
            }  # fmt: skip


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", nargs="+", type=int, default=[8, 32, 128])
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--workload", choices=WORKLOADS, action="append")
    parser.add_argument("--temp-root", type=Path)
    parser.add_argument("--profile", action="store_true")
    args = parser.parse_args()
    if any(not 1 <= size <= 512 for size in args.sizes) or not 1 <= args.repeats <= 25:
        parser.error("sizes must be 1–512 and repeats 1–25")
    rows = [measure(name, size, args.repeats, args.temp_root, args.profile)
            for name in (args.workload or WORKLOADS) for size in args.sizes]  # fmt: skip
    print(pretty({"protocol": "synthetic-operations-v1", "python": platform.python_version(),
                  "system": platform.system(), "machine": platform.machine(),
                  "repeats": args.repeats, "rows": rows}), end="")  # fmt: skip


if __name__ == "__main__":
    main()
