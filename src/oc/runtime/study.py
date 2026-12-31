"""Reproducible, consent-gated dry-run specifications for quantization comparisons."""

from __future__ import annotations

from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import SCHEMA_VERSION
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.runtime.artifacts import FORMATS, check_record
from oc.runtime.hardware import BACKENDS
from oc.runtime.reasons import RuntimeReason as R
from oc.runtime.scheduling import QUANTIZATION

# An exact baseline for retrieval, bounded outputs for the three assisted tasks.
WORKLOADS = {
    "scientific_explanation": (384, "claim_support_and_abstention"),
    "code_reasoning": (768, "functional_checks_and_regression"),
    "document_retrieval": (0, "recall_and_citation_precision"),
    "mathematical_reasoning": (256, "exact_answers_and_stated_assumptions"),
}


def _held_files(record: Any) -> tuple[tuple[str, ...], str, str]:
    files = {item["path"]: item["digest"] for item in record["files"]}
    return (
        tuple(files[path] for path in record["tokenizer"]["files"]),
        files[record["template"]["path"]],
        files[record["license"]["path"]],
    )


def plan_study(baseline: Any, variant: Any, protocol: Any) -> dict[str, Any]:
    """Freeze paired cells, quality criteria and sample requirements before measurements."""
    validate(protocol, "v1/runtime/study_request.schema.json")
    first, second = check_record(baseline), check_record(variant)
    backend = protocol["backend"]
    if (
        first == second
        or baseline["quantization"] == variant["quantization"]
        or baseline["source"] != variant["source"]
        or baseline["license"]["id"] != variant["license"]["id"]
        or baseline["tokenizer"]["revision"] != variant["tokenizer"]["revision"]
        or _held_files(baseline) != _held_files(variant)
        or protocol["accelerator"] not in BACKENDS[backend]
    ):
        raise OcError(
            R.RUNTIME_PLANNING_INVALID, "a paired quantization study needs matching controls"
        )
    for record in (baseline, variant):
        quantization = record["quantization"]
        if (
            record["format"] != FORMATS[backend]
            or QUANTIZATION[record["format"]].get(quantization["method"]) != quantization["bits"]
        ):
            raise OcError(
                R.RUNTIME_QUANTIZATION_UNSUPPORTED, "one arm is unsupported on this backend"
            )
    workloads = [
        {
            "workload": name,
            "output_tokens": output,
            "quality_metric": metric,
            "control": "exact_retrieval" if name == "document_retrieval" else "reference_precision",
        }
        for name, (output, metric) in sorted(WORKLOADS.items())
    ]
    cells = [
        {
            "case_id": f"{profile['workload']}-{arm}-{length}-{slots}-{path}",
            "workload": profile["workload"],
            "arm": arm,
            "input_tokens": length,
            "output_tokens": profile["output_tokens"],
            "sessions": slots,
            "path": path,
        }
        for profile in workloads
        for arm in (
            ("exact_retrieval",)
            if profile["workload"] == "document_retrieval"
            else ("reference_precision", "quantized")
        )
        for length in (4096, 16384, 32768)
        for slots in (1, 2)
        for path in ("cold", "warm")
    ]
    if baseline["quantization"]["bits"] < 16 or variant["quantization"]["bits"] >= 16:
        raise OcError(R.RUNTIME_PLANNING_INVALID, "the baseline must have higher weight precision")
    body = {
        "schema_version": SCHEMA_VERSION,
        "protocol": protocol,
        "baseline_digest": first,
        "variant_digest": second,
        "workloads": workloads,
        "cells": cells,
        "metrics": [
            "quality",
            "first_token_ms",
            "latency_ms",
            "throughput",
            "peak_memory_bytes",
            "energy_millijoules",
        ],
        "successful_samples_per_cell": 20,
        "authorizes_execution": False,
    }
    out = body | {"study_digest": digest_object("runtime_quantization_study", body)}
    validate(out, "v1/runtime/study_plan.schema.json")
    return out
