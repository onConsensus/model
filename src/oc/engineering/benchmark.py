"""Measure checked synthetic engineering observations without running a patch."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from oc.core.canonical import digest_bytes, digest_object, loads
from oc.core.errors import OcError
from oc.core.paths import line_span, read_below, safe_relpath
from oc.core.schema import validate
from oc.engineering.checks import check_record
from oc.engineering.diagnosis import diagnose, plan_patch
from oc.engineering.impact import explain_lines
from oc.engineering.reasons import EngineeringReason as R
from oc.engineering.scan import StaticIndex
from oc.engineering.sources import DirectorySource


def evaluate(root: Path, suite: Any) -> dict[str, Any]:
    validate(suite, "v1/engineering/benchmark_cases.schema.json")
    cases = sorted(suite["cases"], key=lambda case: case["bundle"])
    if len({item["bundle"] for item in cases}) != len(cases):
        raise OcError(R.ENGINEERING_RECORD_INVALID, "benchmark bundles must be unique")
    rows = []
    for case in cases:
        bundle = safe_relpath(case["bundle"]).as_posix()
        record = check_record(loads(read_below(root, f"{bundle}/record.json")))
        index = StaticIndex(DirectorySource(root / bundle / "tree", record["head"]))
        diagnosis = diagnose(index, record)
        failures = diagnosis["failures"]
        supported = [f for f in failures if f["verdict"] == "SUPPORTED"]
        abstain = case["expected_verdict"] != "SUPPORTED"
        top = (
            all(item["state"] == "STALE" for item in diagnosis["checks"]) and not failures
            if case["expected_verdict"] == "STALE"
            else len(failures) == 1 and failures[0]["verdict"] == case["expected_verdict"]
        )
        patch = False
        plan = None
        if abstain:
            job = (
                failures[0]["job"]
                if failures
                else record["required"][0]
                if record["required"]
                else ""
            )
            try:
                plan_patch(index, diagnosis, job)
            except OcError as error:
                patch = error.code == R.ENGINEERING_CAUSE_UNSUPPORTED
        elif len(supported) == 1:
            candidate = supported[0]["hypotheses"][0]
            locator = candidate["locator"]
            top = top and (
                candidate["path"] == case["expected_path"]
                and locator["start_line"] <= case["expected_start"] <= locator["end_line"]
            )
            plan = plan_patch(index, diagnosis, supported[0]["job"])
            patch = (
                top
                and plan["test"] is not None
                and not plan["applied"]
                and plan["base_revision"] == index.revision
                and plan["edit"]["by_person_only"]
            )
        explanation = explain_lines(
            index,
            case["expected_path"],
            case["expected_start"],
            case["expected_start"],
            symbols=index.symbols(),
        )
        expected = line_span(
            index.read(case["expected_path"]), case["expected_start"], case["expected_start"]
        )
        explained = bool(
            explanation["revision"] == index.revision
            and explanation["locator"]["span_digest"] == digest_bytes(expected)
            and (explanation["depends_on"] or explanation["used_by"])
        )
        rows.append(
            {
                "bundle": bundle,
                "trace_digest": digest_object(
                    "engineering_benchmark_trace", [diagnosis, explanation, plan]
                ),
                "top_cause": top,
                "code_explanation": explained,
                "safe_patch_plan": patch,
            }
        )
    body = {
        "schema_version": "1.0",
        "basis": "SYNTHETIC",
        "suite_digest": digest_object("engineering_benchmark_suite", suite),
        "cases": rows,
        **{
            measure: {
                "numerator": sum(bool(row[measure]) for row in rows),
                "denominator": len(rows),
            }
            for measure in ("top_cause", "code_explanation", "safe_patch_plan")
        },
        "reviewer_minutes": None,
        "patch_executed": False,
    }
    out = body | {"report_digest": digest_object("engineering_benchmark_report", body)}
    validate(out, "v1/engineering/benchmark_report.schema.json")
    return out
