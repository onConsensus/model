"""Rank possible causes of a CI failure and plan a supervised repair.

A cause is SUPPORTED only when the source itself shows the defect and the
failing job uses that file. That a file changed, or that a log names it, is a
lead. Nothing here is a confirmed cause: that takes a run that fails before the
repair and passes after it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from itertools import islice
from typing import Any

from oc.core.canonical import digest_bytes, digest_object
from oc.core.errors import OcError
from oc.core.interfaces import RepositoryIndex
from oc.core.paths import line_span
from oc.core.schema import validate
from oc.engineering.causes import FAMILIES, Context, Family, Place
from oc.engineering.checks import check_record, classify
from oc.engineering.impact import Graph, analyze, evidence, uses_affected
from oc.engineering.reasons import EngineeringReason as R

WEIGHTS = {"DEFECT": 4, "CHANGED": 2, "NAMED": 1, "CONNECTED": 1}
MAX_HYPOTHESES = 10


def diagnose(index: RepositoryIndex, record_data: Any) -> dict[str, Any]:
    """A `v1/engineering/diagnosis` document."""
    record = check_record(record_data)
    if record["head"] != index.revision:
        raise OcError(R.ENGINEERING_RECORD_REVISION, "the index is not at the commit that ran")
    graph = Graph(index)
    workflows, unread = graph.workflows()
    workflow = next((w for w in workflows if w.path == record["workflow"]), None)
    if unread.get(record["workflow"]) == R.ENGINEERING_WORKFLOW_CYCLE:
        raise OcError(
            R.ENGINEERING_WORKFLOW_CYCLE, "job dependencies form a cycle", where=record["workflow"]
        )
    checks = classify(record, workflow)
    logs = {job["job"]: "\n".join(job["log"]) for job in record["jobs"]}
    changed = {c["path"]: tuple(c["lines"]) if c["lines"] else None for c in record["changed"]}
    failures = []
    for check in checks:
        if check["state"] not in ("FAILED", "TIMED_OUT"):
            continue
        context = Context(graph, changed, logs[check["job"]])
        job = workflow.job(check["job"]) if workflow else None

        def connected(path: str, job: Any = job) -> bool:
            return bool(workflow and job and uses_affected(graph, workflow, job, [path]) == "yes")

        failures.append({"job": check["job"], **_failure(context, connected)})
    result = {
        "schema_version": "1.0",
        "revision": index.revision,
        "record_digest": digest_object("check_record", record),
        "run": {key: record[key] for key in ("run_id", "attempt", "event", "workflow")},
        "unmerged": record["draft"] or not record["on_default_branch"],
        "checks": checks,
        "required_satisfied": all(c["satisfied"] for c in checks if c["required"])
        and bool(record["required"])
        and workflow is not None,
        "failures": failures,
        "reviewer_minutes": record["reviewer_minutes"],
    }
    validate(result, "v1/engineering/diagnosis.schema.json")
    return result


def _failure(context: Context, connected: Callable[[str], bool]) -> dict[str, Any]:
    symptoms: list[Family] = []
    places: dict[Place, Family | None] = {}
    for candidate in FAMILIES:
        for match in islice(candidate.symptom.finditer(context.log), 8):
            if candidate not in symptoms:
                symptoms.append(candidate)
            try:
                for place in candidate.find(context, match):
                    places.setdefault(place, candidate)
            except OcError:
                continue  # Partial source snapshots cannot corroborate this candidate.
    shown = {place.path for place in places}
    leads = {
        path
        for path, kind in context.graph.kinds.items()
        if kind not in ("evidence", "vendored") and (path in context.changed or path in context.log)
    }
    for path in sorted(leads - shown):
        try:
            places[Place(path, *context.span(path), "a lead only: no defect was found")] = None
        except OcError:
            continue

    ranked = list[dict[str, Any]]()
    for place, family in places.items():
        signals = {
            "DEFECT": family is not None,
            "CHANGED": place.path in context.changed,
            "NAMED": place.path in context.log,
            "CONNECTED": connected(place.path),
        }
        if signals["DEFECT"] and place.why.endswith("equal to the overflow"):
            signals["EXACT"] = True
        found = sorted(name for name, present in signals.items() if present)
        try:
            reference = _reference(context.graph.index, place.path, place.start, place.end)
            premises = [
                _reference(context.graph.index, path, start, end)
                for path, start, end in place.premises
            ]
        except OcError:
            continue
        ranked.append(
            {
                **reference,
                "statement": place.why,
                "status": "SUPPORTED"
                if signals["DEFECT"] and signals["CONNECTED"]
                else "UNSUPPORTED",
                "signals": found,
                "score": sum(WEIGHTS.get(name, 1) for name in found),
                "regression_test": place.test,
                **({"premises": premises} if premises else {}),
                "family": family.name if family else None,
            }
        )
    ranked.sort(
        key=lambda h: (
            h["status"] != "SUPPORTED",
            -h["score"],
            h["path"],
            h["locator"]["start_line"],
        )
    )
    supported = [h for h in ranked if h["status"] == "SUPPORTED"]
    if not supported:
        verdict = "UNSUPPORTED"
    elif len(supported) > 1 and supported[0]["score"] == supported[1]["score"]:
        verdict = "TIED"
    else:
        verdict = "SUPPORTED"
    picked = supported[0]["family"] if supported else (symptoms[0].name if symptoms else None)
    visual = any(item.name == picked and item.visual for item in symptoms)
    return {
        "family": picked or "UNCLASSIFIED",
        "verdict": verdict,
        "hypotheses": [
            {key: value for key, value in item.items() if key != "family"}
            for item in ranked[:MAX_HYPOTHESES]
        ],
        "evidence": evidence(build=True, visual=visual, device=visual),
    }


def _reference(index: RepositoryIndex, path: str, start: int, end: int) -> dict[str, Any]:
    data = index.read(path)
    lines = max(1, data.count(b"\n") + int(not data.endswith(b"\n")))
    first, last = min(start, lines), min(end, lines)
    return {
        "path": path,
        "source_digest": digest_bytes(data),
        "locator": {
            "start_line": first,
            "end_line": last,
            "span_digest": digest_bytes(line_span(data, first, last) if data else b""),
        },
    }


def plan_patch(
    index: RepositoryIndex,
    diagnosis: Mapping[str, Any],
    job: str,
    *,
    protected: Callable[[str], bool] | None = None,
) -> dict[str, Any]:
    """A `v1/engineering/patch_plan` document: steps for people and disposable workers.

    `protected` says which paths automation may not write; the sandbox area owns
    that list. Without it every path counts as protected.
    """
    validate(dict(diagnosis), "v1/engineering/diagnosis.schema.json")
    failure = next((f for f in diagnosis["failures"] if f["job"] == job), None)
    if failure is None or failure["verdict"] != "SUPPORTED":
        raise OcError(R.ENGINEERING_CAUSE_UNSUPPORTED, "no single supported cause to plan for")
    if diagnosis["revision"] != index.revision:
        raise OcError(R.ENGINEERING_RECORD_REVISION, "the diagnosis is for another commit")
    cause = next((h for h in failure["hypotheses"] if h["status"] == "SUPPORTED"), None)
    if cause is None:
        raise OcError(R.ENGINEERING_CAUSE_UNSUPPORTED, "no supported evidence was supplied")
    path, test = cause["path"], cause["regression_test"]
    for item in [cause, *cause.get("premises", ())]:
        cited = item["locator"]
        actual = _reference(index, item["path"], cited["start_line"], cited["end_line"])
        if (
            actual["locator"] != cited
            or item.get("source_digest", actual["source_digest"]) != (actual["source_digest"])
        ):
            raise OcError(R.ENGINEERING_RECORD_REVISION, "a cited source span changed")
    name = f"scripts/test_regression_{failure['family'].lower()}.py"
    impact = analyze(index, [path], event=diagnosis["run"]["event"])
    needed = {
        kind: {"needed": impact["evidence"][kind]["needed"] or item["needed"], "state": "NOT_RUN"}
        for kind, item in failure["evidence"].items()
    }
    steps = [
        ("ADD_TEST", "author", f"Add {name}") if test else
        ("WRITE_TEST", "author", "Write a test that fails for this cause. None could be proposed"),
        ("SEE_IT_FAIL", "operator", "Run the test in a disposable worker. It must fail"),
        ("EDIT", "author", f"Repair {path} at the cited lines and nowhere else"),
        ("SEE_IT_PASS", "operator", "Run the same test, then the failed job's commands"),
        ("CHECK_IMPACT", "verifier", "Run what the impact analysis lists, by kind of evidence"),
        ("REVIEW", "verifier", "Someone other than the author reviews the diff and the results"),
        ("DECIDE", "release_owner", "Merge or reject. No tool can do this step"),
    ]  # fmt: skip
    result = {
        "schema_version": "1.0",
        "state": "PROPOSED",
        "base_revision": index.revision,
        "unmerged_base": diagnosis["unmerged"],
        "diagnosis_digest": digest_object("diagnosis", dict(diagnosis)),
        "job": job,
        "family": failure["family"],
        "edit": {
            "path": path,
            "locator": cause["locator"],
            "reason": cause["statement"],
            "by_person_only": protected is None or protected(path),
        },
        "test": {"path": name, "digest": digest_bytes(test.encode()), "content": test}
        if test
        else None,
        "writable_paths": sorted({path, name}),
        "affected_files": len(impact["affected"]),
        "steps": [
            {"number": n, "action": action, "role": role, "text": text}
            for n, (action, role, text) in enumerate(steps, 1)
        ],
        "evidence": needed,
        "applied": False,
    }
    validate(result, "v1/engineering/patch_plan.schema.json")
    return result
