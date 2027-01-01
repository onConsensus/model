"""What a change can affect, and what a file or line is connected to.

Both work on any `RepositoryIndex`. They report static connections only: nothing
is built, run or measured, so every kind of evidence starts as NOT_RUN.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from oc.core.canonical import digest_bytes
from oc.core.contracts import Receipt
from oc.core.errors import OcError
from oc.core.interfaces import Edge, RepositoryIndex
from oc.core.paths import line_span, safe_relpath
from oc.core.schema import validate
from oc.engineering.reasons import EngineeringReason as R
from oc.engineering.scan import Symbol, reaches
from oc.engineering.workflows import Job, Workflow, parse_workflow, triggered

# How a file is affected decides what it passes on. A new template changes what a
# page looks like, not the page's source, so nothing that reads the source follows.
#   source  its own bytes change       code    it behaves differently
#   output  what it renders changes    input   it reads something that changed
#   end     nothing further
_BECOMES = {
    "written_by": "source", "imports": "code", "mentions": "input",
    "includes": "output", "layout": "output", "asset": "output", "data": "output",
    "lists": "output", "member": "output", "config": "output",
    "tests": "test", "documents": "end", "runs": "end", "study_input": "input",
}  # fmt: skip
_PASSES = {
    "source": frozenset(_BECOMES),
    "code": frozenset({"imports", "tests", "mentions", "runs", "written_by", "study_input"}),
    "output": frozenset({"includes", "layout", "asset", "imports"}),
    "input": frozenset({"runs", "written_by"}),
    "test": frozenset({"runs"}),
    "end": frozenset[str](),
}
_BUILT = frozenset({"page", "template", "style", "data", "config"})
_DRAWN = frozenset({"style", "template"})


@dataclass(frozen=True, slots=True)
class Reached:
    path: str
    certain: bool
    chain: tuple[Edge, ...]


class Graph:
    """Reverse dependencies, with directory targets resolved per file."""

    def __init__(self, index: RepositoryIndex) -> None:
        self.index = index
        self.kinds = {file.path: file.kind for file in index.files()}
        self.edges = tuple(index.edges())
        self._by_target: dict[str, list[Edge]] = {}
        for edge in self.edges:
            self._by_target.setdefault(edge.target, []).append(edge)

    def users(self, path: str) -> list[Edge]:
        """Edges whose target is this file or a directory above it."""
        parts = path.split("/")
        names = [path, "./", *("/".join(parts[:n]) + "/" for n in range(1, len(parts)))]
        return [edge for name in names for edge in self._by_target.get(name, [])]

    def missing(self, edge: Edge) -> bool:
        """A reference to a file that is not there."""
        return edge.resolved and not edge.target.endswith("/") and edge.target not in self.kinds

    def affected(self, changed: Sequence[str]) -> dict[str, Reached]:
        """Everything reachable: certain chains first, then those with one unsettled link."""
        found = {path: Reached(path, True, ()) for path in sorted(changed)}
        seen = {(path, "source"): reached for path, reached in found.items()}
        for certain in (True, False):
            queue = deque(sorted(seen.items(), key=lambda item: item[0]))
            while queue:
                (path, state), here = queue.popleft()
                for edge in self.users(path):
                    if edge.relation not in _PASSES[state]:
                        continue
                    # One unsettled link per chain. A guess built on a guess reaches
                    # almost every file and would tell the reader nothing.
                    if not edge.resolved and (certain or not here.certain):
                        continue
                    became = _BECOMES[edge.relation]
                    if edge.relation == "imports" and self.kinds.get(edge.source) == "style":
                        became = "output"
                    if edge.relation == "config" and self.kinds.get(edge.source) in (
                        "script",
                        "experiment",
                        "test",
                    ):
                        became = "test" if self.kinds[edge.source] == "test" else "code"
                    if (edge.source, became) in seen:
                        continue
                    sure = here.certain and edge.resolved
                    reached = Reached(edge.source, sure, (*here.chain, edge))
                    seen[edge.source, became] = reached
                    found.setdefault(edge.source, reached)
                    queue.append(((edge.source, became), reached))
        return found

    def workflows(self) -> tuple[tuple[Workflow, ...], dict[str, str]]:
        parsed, unread = [], {}
        for path in sorted(p for p, kind in self.kinds.items() if kind == "workflow"):
            try:
                text = self.index.read(path).decode("utf-8")
                parsed.append(parse_workflow(path, text.replace("\r\n", "\n")))
            except OcError as error:
                unread[path] = str(error.code)
            except UnicodeDecodeError:
                unread[path] = str(R.ENGINEERING_NOT_SCANNED)
        return tuple(parsed), unread

    def job_uses(self, workflow: Workflow, job: Job) -> list[Edge]:
        return [
            edge
            for edge in self.edges
            if edge.source == workflow.path and job.line <= edge.line <= job.end_line
        ]


def edge_dict(edge: Edge) -> dict[str, Any]:
    return {
        "source": edge.source,
        "line": edge.line,
        "target": edge.target,
        "relation": edge.relation,
        "resolved": edge.resolved,
    }


def analyze(
    index: RepositoryIndex, changed: Sequence[str], *, event: str = "pull_request"
) -> dict[str, Any]:
    """A `v1/engineering/impact` document."""
    if not changed:
        raise OcError(R.ENGINEERING_FILE_UNKNOWN, "no changed path was given")
    changed = sorted({safe_relpath(path).as_posix() for path in changed})
    graph = Graph(index)
    reached = graph.affected(changed)
    unknowns = {(str(code), path) for path, code in getattr(index, "unscanned", {}).items()}

    changes = []
    for path in changed:
        present = path in graph.kinds
        broken = [] if present else [e for e in graph.users(path) if graph.missing(e)]
        if broken:
            unknowns |= {(str(R.ENGINEERING_REFERENCE_MISSING), e.source) for e in broken}
        tests = any(edge.relation == "tests" for edge in graph.users(path))
        kind = graph.kinds.get(path)
        if kind in ("script", "template", "data", "style", "workflow") and not tests:
            unknowns.add((str(R.ENGINEERING_NO_TEST_FOUND), path))
        changes.append({"path": path, "present": present, "kind": kind})

    workflows, unread = graph.workflows()
    unknowns |= {(code, path) for path, code in unread.items()}
    build = _build(graph, reached)
    runs = []
    for workflow in workflows:
        jobs = []
        for job in workflow.jobs:
            uses = [_use(edge, reached, build) for edge in graph.job_uses(workflow, job)]
            jobs.append(
                {
                    "job": job.job_id,
                    "line": job.line,
                    "needs": list(job.needs),
                    "conditional": job.condition is not None,
                    "permissions": job.permissions
                    if job.permissions is not None
                    else workflow.permissions,
                    "uses_affected": max(uses, key=_USES.index, default="no"),
                }
            )
        trigger = next((t for t in workflow.triggers if t.event == event), None)
        started = triggered(trigger, changed) if trigger else False
        state = "NOT_SUBSCRIBED" if trigger is None else {
            True: "TRIGGERED", False: "FILTERED_OUT", None: "UNKNOWN"
        }[started]  # fmt: skip
        if state != "TRIGGERED" and all(job["uses_affected"] == "no" for job in jobs):
            continue
        runs.append({"path": workflow.path, "name": workflow.name, "state": state, "jobs": jobs})

    unknowns |= {
        (str(R.ENGINEERING_REFERENCE_DYNAMIC), r.chain[-1].source)
        for r in reached.values()
        if r.chain and not r.chain[-1].resolved
    }
    drawn = bool({graph.kinds.get(path) for path in changed} & _DRAWN)
    result = {
        "schema_version": "1.0",
        "revision": index.revision,
        "event": event,
        "changed": changes,
        "affected": [
            {
                "path": r.path,
                "kind": graph.kinds.get(r.path, "absent"),
                "certainty": "certain" if r.certain else "possible",
                "via": [edge_dict(edge) for edge in r.chain],
            }
            for r in sorted(reached.values(), key=lambda r: r.path)
            if r.chain
        ],
        "workflows": runs,
        "evidence": evidence(build=build != "no", visual=drawn, device=drawn),
        "unknowns": [{"code": c, "path": p} for c, p in sorted(unknowns)],
    }
    validate(result, "v1/engineering/impact.schema.json")
    return result


_USES = ("no", "possibly", "yes")


def _use(edge: Edge, reached: dict[str, Reached], build: str) -> str:
    """Whether the thing a job runs is affected. A Jekyll build reads the whole site."""
    if edge.target == "_config.yml":
        return build
    found = [r.certain for path, r in reached.items() if reaches(edge, path)]
    return "no" if not found else "yes" if edge.resolved and any(found) else "possibly"


def _build(graph: Graph, reached: dict[str, Reached]) -> str:
    shown = [r.certain for path, r in reached.items() if graph.kinds.get(path) in _BUILT]
    return "no" if not shown else "yes" if any(shown) else "possibly"


def uses_affected(graph: Graph, workflow: Workflow, job: Job, changed: Sequence[str]) -> str:
    """Whether this job runs or builds anything affected: yes, possibly or no."""
    reached = graph.affected(changed)
    uses = [_use(e, reached, _build(graph, reached)) for e in graph.job_uses(workflow, job)]
    return max(uses, key=_USES.index, default="no")


def evidence(*, build: bool, visual: bool, device: bool) -> dict[str, dict[str, Any]]:
    """Three separate kinds of evidence. One never stands in for another."""
    return {
        name: {"needed": needed, "state": "NOT_RUN"}
        for name, needed in (("build", build), ("visual", visual), ("device", device))
    }


def explain_lines(
    index: RepositoryIndex,
    path: str,
    start: int,
    end: int,
    *,
    symbols: Iterable[Symbol] = (),
    receipts: Iterable[Receipt] = (),
) -> dict[str, Any]:
    """A `v1/engineering/explanation` document: what these exact lines connect to."""
    graph = Graph(index)
    if path not in graph.kinds:
        raise OcError(R.ENGINEERING_FILE_UNKNOWN, "no such file at this revision", where=path)
    data = index.read(path)
    digest = digest_bytes(data)
    used = [e for e in graph.edges if e.source == path and start <= e.line <= end]
    users = graph.users(path)
    unknowns = {(str(R.ENGINEERING_REFERENCE_MISSING), e.target) for e in used if graph.missing(e)}
    unknowns |= {
        (str(R.ENGINEERING_REFERENCE_DYNAMIC), e.source) for e in (*used, *users) if not e.resolved
    }
    if path in (skipped := getattr(index, "unscanned", {})):
        unknowns.add((str(skipped[path]), path))
    reached = graph.affected([path])
    tests = sorted(p for p in reached if graph.kinds.get(p) == "test" and p != path)
    if not tests:
        unknowns.add((str(R.ENGINEERING_NO_TEST_FOUND), path))
    jobs = [
        {"workflow": workflow.path, "job": job.job_id, "line": edge.line, "runs": edge.target}
        for workflow in graph.workflows()[0]
        for job in workflow.jobs
        for edge in graph.job_uses(workflow, job)
        if edge.resolved and (edge.target == path or edge.target in tests)
    ]
    cited = []
    for receipt in receipts:
        for source in receipt.evidence_refs:
            if source.path == path:
                current = source.digest == digest and source.revision == index.revision
                cited.append(
                    {
                        "receipt_digest": receipt.digest,
                        "task_id": receipt.task_id,
                        "status": str(receipt.status),
                        "current": current,
                    }
                )
                if not current:
                    unknowns.add((str(R.ENGINEERING_RECEIPT_STALE), path))
    result = {
        "schema_version": "1.0",
        "revision": index.revision,
        "path": path,
        "kind": graph.kinds[path],
        "digest": digest,
        "locator": {
            "start_line": start,
            "end_line": end,
            "span_digest": digest_bytes(line_span(data, start, end)),
        },
        "symbols": [
            {"name": s.name, "kind": s.kind, "line": s.line}
            for s in symbols
            if s.path == path and s.line <= end and start <= (s.end_line or s.line)
        ],
        "depends_on": [edge_dict(edge) for edge in used],
        "used_by": [edge_dict(edge) for edge in users],
        "tests": tests,
        "jobs": jobs,
        "receipts": sorted(cited, key=lambda c: str(c["receipt_digest"])),
        "unknowns": [{"code": c, "path": p} for c, p in sorted(unknowns)],
    }
    validate(result, "v1/engineering/explanation.schema.json")
    return result
