"""Read-only change, proposed regression and scientific validation assessments."""

from __future__ import annotations

import ast
from collections.abc import Mapping
from typing import Any

from oc.core.canonical import digest_bytes, digest_object
from oc.core.errors import OcError
from oc.core.interfaces import RepositoryIndex
from oc.core.paths import safe_relpath
from oc.core.schema import validate
from oc.engineering.compatibility import assess_changes
from oc.engineering.impact import analyze
from oc.engineering.languages import strict_json
from oc.engineering.reasons import EngineeringReason as R
from oc.engineering.scan import MAX_TEXT
from oc.sandbox.proposals import PROTECTED, matches

MODEL_GUARDS = (
    "AGENTS.md",
    "pyproject.toml",
    "requirements-*.txt",
    "tests/fixtures/synthetic/evaluation/**",
)


def changed_paths(base: RepositoryIndex, head: RepositoryIndex) -> list[dict[str, Any]]:
    """Compare Git object identities at two revisions, with no working-tree diff."""
    old, new = ({file.path: file for file in index.files()} for index in (base, head))
    changes = []
    for path in sorted(old.keys() | new.keys()):
        left, right = old.get(path), new.get(path)
        a, b = left.blob_digest if left else None, right.blob_digest if right else None
        if a != b:
            changes.append(
                {
                    "path": path,
                    "before": a,
                    "after": b,
                    "change": "ADDED" if a is None else "DELETED" if b is None else "MODIFIED",
                }
            )
    return changes


def review_change(base: RepositoryIndex, head: RepositoryIndex) -> dict[str, Any]:
    changes = changed_paths(base, head)
    names = [entry["path"] for entry in changes]
    previous, current = (analyze(index, names) if names else None for index in (base, head))
    compatible = assess_changes(base, head, names) if names else None
    tests: dict[str, set[str]] = {}
    experiment = set()
    for label, result in (("base", previous), ("head", current)):
        if result is None:
            continue
        for row in (*result["changed"], *result["affected"]):
            if row["kind"] == "test":
                tests.setdefault(row["path"], set()).add(label)
            if row["kind"] == "experiment":
                experiment.add(row["path"])
    findings: list[dict[str, Any]] = []
    for entry in changes:
        path = entry["path"]
        if any(matches(pattern, path) for pattern in (*PROTECTED, *MODEL_GUARDS)):
            findings.append(
                {"path": path, "severity": "HIGH", "code": "ENGINEERING_PROTECTED_CHANGE"}
            )
        if path.startswith(
            (
                "src/oc/evaluation/",
                "contracts/v1/evaluation/",
                "tests/fixtures/synthetic/evaluation/",
            )
        ):
            findings.append(
                {"path": path, "severity": "HIGH", "code": "ENGINEERING_EVALUATION_REPLAY_REQUIRED"}
            )
        if path.startswith(
            (
                "src/oc/manifest/",
                "src/oc/statistics/",
                "src/oc/design/",
                "src/oc/replication/",
                "methodology/",
            )
        ):
            experiment.add(path)
    findings.extend(
        {"path": path, "severity": "HIGH", "code": "ENGINEERING_SCIENTIFIC_REVIEW_REQUIRED"}
        for path in sorted(experiment)
    )
    body = {
        "schema_version": "1.0",
        "base_revision": base.revision,
        "revision": head.revision,
        "changes": changes,
        "base_impact": previous,
        "head_impact": current,
        "compatibility": compatible,
        "validation_risks": findings,
        "test_plan": [
            {"path": path, "seen_at": sorted(labels), "state": "NOT_RUN"}
            for path, labels in sorted(tests.items())
        ],
        "status": "REVIEW_REQUIRED" if changes else "NO_CHANGES",
        "authorizes_execution": False,
        "grants_approval": False,
    }
    result = body | {"review_digest": digest_object("engineering.change_review", body)}
    validate(result, "v1/engineering/change_review.schema.json")
    return result


def _observe(index: RepositoryIndex, probe: Mapping[str, Any]) -> dict[str, Any]:
    """Inspect literals and declarations without importing proposed code."""
    try:
        raw = index.read(probe["path"])
    except OcError:
        return {"result": "UNKNOWN", "digest": None}
    if len(raw) > MAX_TEXT:
        return {"result": "UNKNOWN", "digest": digest_bytes(raw)}
    observed = None
    try:
        if probe["kind"] == "json_value":
            observed = strict_json(raw)
            for key in probe["selector"]:
                observed = observed[key]
        else:
            (name,) = probe["selector"]
            tree = ast.parse(raw)
            if probe["kind"] == "python_export":
                observed = any(
                    isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
                    and node.name == name
                    for node in tree.body
                )
            else:
                bindings = [
                    node.value
                    for node in tree.body
                    if isinstance(node, ast.Assign)
                    and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name)
                    and node.targets[0].id == name
                ]
                if len(bindings) != 1:
                    return {"result": "UNKNOWN", "digest": digest_bytes(raw)}
                observed = ast.literal_eval(bindings[0])
    except (SyntaxError, ValueError, KeyError, TypeError, RecursionError):
        return {"result": "UNKNOWN", "digest": digest_bytes(raw)}
    expected = probe["expected"]
    return {
        "result": "PASS" if type(expected) is type(observed) and observed == expected else "FAIL",
        "digest": digest_bytes(raw),
    }


def assess_patch(base: RepositoryIndex, head: RepositoryIndex, request: Any) -> dict[str, Any]:
    """Compare authorized disposable fixture scope and a private-free static regression rubric."""
    validate(request, "v1/engineering/patch_assessment_request.schema.json")
    if base.revision == head.revision or (base.revision, head.revision) != (
        request["base_revision"],
        request["revision"],
    ):
        raise OcError(R.ENGINEERING_RECORD_REVISION, "the assessment names other revisions")
    allowed = {safe_relpath(path).as_posix() for path in request["allowed_paths"]}
    review = review_change(base, head)
    changed = {row["path"] for row in review["changes"]}
    probes = request["probes"]
    if (
        len({probe["id"] for probe in probes}) != len(probes)
        or sum(p["target"] for p in probes) != 1
    ):
        raise OcError(R.ENGINEERING_RECORD_INVALID, "use unique probes and one target regression")
    for probe in probes:
        safe_relpath(probe["path"])
        if probe["kind"] != "json_value" and len(probe["selector"]) != 1:
            raise OcError(R.ENGINEERING_RECORD_INVALID, "a Python probe selects one declaration")
    scope = sorted(
        path
        for path in changed
        if path not in allowed or any(matches(rule, path) for rule in (*PROTECTED, *MODEL_GUARDS))
    )
    paired = []
    for probe in sorted(probes, key=lambda item: item["id"]):
        left, right = (_observe(index, probe) for index in (base, head))
        expected_before = "FAIL" if probe["target"] else "PASS"
        passed = left["result"] == expected_before and right["result"] == "PASS"
        paired.append(
            {
                "id": probe["id"],
                "target": probe["target"],
                "path": probe["path"],
                "before": left,
                "after": right,
                "matched": passed,
            }
        )
    body = {
        "schema_version": "1.0",
        "base_revision": base.revision,
        "revision": head.revision,
        "request_digest": digest_object("engineering.patch_request", request),
        "review_digest": review["review_digest"],
        "out_of_scope": scope,
        "probes": paired,
        "status": "STATIC_REGRESSION_RESOLVED"
        if changed and not scope and all(row["matched"] for row in paired)
        else "NO_DECISION",
        "executed": False,
        "grants_approval": False,
    }
    result = body | {"assessment_digest": digest_object("engineering.patch_assessment", body)}
    validate(result, "v1/engineering/patch_assessment.schema.json")
    return result
