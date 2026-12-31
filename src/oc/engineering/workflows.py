"""GitHub Actions workflows as data: triggers, jobs, needs, permissions, steps."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter

from oc.core.errors import OcError
from oc.engineering.reasons import EngineeringReason as R
from oc.engineering.yamlish import Node, parse, strings


@dataclass(frozen=True, slots=True)
class Step:
    name: str
    line: int
    uses: str
    run: str
    run_line: int
    directory: str
    condition: str | None


@dataclass(frozen=True, slots=True)
class Job:
    """`end_line` is inclusive. `permissions` is None when it inherits the workflow's."""

    job_id: str
    name: str
    line: int
    end_line: int
    needs: tuple[str, ...]
    condition: str | None
    permissions: dict[str, str] | None
    steps: tuple[Step, ...]
    reusable: str = ""


@dataclass(frozen=True, slots=True)
class Trigger:
    event: str
    paths: tuple[str, ...]
    paths_ignore: tuple[str, ...]
    branches: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Workflow:
    path: str
    name: str
    permissions: dict[str, str] | None
    triggers: tuple[Trigger, ...]
    jobs: tuple[Job, ...]

    def job(self, job_id: str) -> Job | None:
        return next((job for job in self.jobs if job.job_id == job_id), None)

    def dependency_order(self) -> tuple[str, ...]:
        try:
            return tuple(
                TopologicalSorter({job.job_id: job.needs for job in self.jobs}).static_order()
            )
        except CycleError:
            raise OcError(
                R.ENGINEERING_WORKFLOW_CYCLE, "job dependencies form a cycle", where=self.path
            ) from None


def _permissions(node: Node | None) -> dict[str, str] | None:
    if node is None:
        return None
    if text := node.text():
        return {"*": text}  # read-all or write-all
    return {key: value.text() or "none" for key, value in node.mapping().items()}


def _folder(node: Node | None) -> str:
    found = node.get("defaults", "run", "working-directory") if node else None
    return (found.text() if found else None) or ""


def _text(node: Node | None, *keys: str) -> str | None:
    found = node.get(*keys) if node else None
    return found.text() if found else None


def parse_workflow(path: str, text: str) -> Workflow:
    root = parse(text)
    on, jobs = root.get("on"), root.get("jobs")
    if on is None or jobs is None or not jobs.mapping():
        raise OcError(R.ENGINEERING_YAML_UNSUPPORTED, "not a workflow", where=path)
    events = on.mapping() or {event: Node(None, on.line) for event in strings(on)}
    triggers = tuple(
        Trigger(
            event,
            strings(node.get("paths")),
            strings(node.get("paths-ignore")),
            strings(node.get("branches")),
        )
        for event, node in events.items()
    )
    starts = [node.line for node in jobs.mapping().values()] + [text.count("\n") + 2]
    found = []
    for (job_id, node), end in zip(jobs.mapping().items(), starts[1:], strict=True):
        steps = []
        for step in (node.get("steps") or Node([], node.line)).nodes():
            run = step.get("run")
            folder = _text(step, "working-directory") or _folder(node) or _folder(root)
            steps.append(
                Step(
                    name=_text(step, "name") or _text(step, "uses") or "run",
                    line=step.line,
                    uses=_text(step, "uses") or "",
                    run=(run.text() if run else None) or "",
                    run_line=run.line if run else step.line,
                    directory=folder,
                    condition=_text(step, "if"),
                )
            )
        # A mapping starts on the line after its key.
        found.append(
            Job(
                job_id=job_id,
                name=_text(node, "name") or job_id,
                line=node.line,
                end_line=end - 1,
                needs=strings(node.get("needs")),
                condition=_text(node, "if"),
                permissions=_permissions(node.get("permissions")),
                steps=tuple(steps),
                reusable=_text(node, "uses") or "",
            )
        )
    known = {job.job_id for job in found}
    if any(need not in known for job in found for need in job.needs):
        raise OcError(R.ENGINEERING_REFERENCE_MISSING, "a job needs an unknown job", where=path)
    name = _text(root, "name") or path
    workflow = Workflow(path, name, _permissions(root.get("permissions")), triggers, tuple(found))
    workflow.dependency_order()
    return workflow


def _glob(pattern: str) -> re.Pattern[str] | None:
    """None for the syntax this does not implement: ? + and character classes."""
    if re.search(r"[?+\[\]]", pattern):
        return None
    body = re.escape(pattern).replace(r"\*\*/", "(?:.*/)?").replace(r"\*\*", ".*")
    return re.compile(body.replace(r"\*", "[^/]*"))


def path_filter(patterns: Sequence[str], path: str) -> bool | None:
    """GitHub's rule: later patterns win and `!` excludes. None if undecidable."""
    result: bool | None = False
    for pattern in patterns:
        regex = _glob(pattern.removeprefix("!"))
        if regex is None:
            result = None
        elif regex.fullmatch(path):
            result = not pattern.startswith("!")
    return result


def triggered(trigger: Trigger, changed: Sequence[str]) -> bool | None:
    """Whether the path filters let this event start the workflow."""
    if trigger.paths:
        found = [path_filter(trigger.paths, path) for path in changed]
        return True if True in found else None if None in found else False
    if trigger.paths_ignore:
        ignored = [path_filter(trigger.paths_ignore, path) for path in changed]
        return True if False in ignored else None if None in ignored else False
    return True
