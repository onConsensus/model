"""Descriptive performance regression checks over predeclared matched runs."""

from __future__ import annotations

from collections.abc import Iterable
from fractions import Fraction
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import parse_time
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.engineering.reasons import EngineeringReason as R


def _median(values: Iterable[Fraction]) -> Fraction:
    ordered = sorted(values)
    return (ordered[len(ordered) // 2] + ordered[(len(ordered) - 1) // 2]) / 2


def compare_performance(protocol: Any, samples: Any) -> dict[str, Any]:
    validate(protocol, "v1/engineering/performance_protocol.schema.json")
    validate(samples, "v1/engineering/performance_samples.schema.json")
    scope = {name: value for name, value in protocol.items() if name != "protocol_digest"}
    digest = digest_object("engineering.performance_protocol", scope)
    if protocol["protocol_digest"] != digest or samples["protocol_digest"] != digest:
        raise OcError(R.ENGINEERING_RECORD_INVALID, "performance records do not bind the protocol")
    if protocol["base_revision"] == protocol["revision"]:
        raise OcError(R.ENGINEERING_RECORD_INVALID, "two different revisions are required")
    frozen = parse_time(protocol["frozen_at"])
    pairs: dict[str, dict[str, Any]] = {}
    seen = set()
    for row in samples["observations"]:
        side = row["side"]
        pair = pairs.setdefault(row["pair"], {})
        revision = protocol["base_revision" if side == "base" else "revision"]
        if (
            row["revision"] != revision
            or row["environment"] != protocol["environment"]
            or row["workload"] != protocol["workload"]
            or row["phase"] != protocol["phase"]
            or parse_time(row["observed_at"]) <= frozen
            or side in pair
            or row["run_id"] in seen
        ):
            raise OcError(
                R.ENGINEERING_RECORD_INVALID, "stale, unmatched or repeated performance run"
            )
        seen.add(row["run_id"])
        pair[side] = row
    basis = {row["basis"] for row in samples["observations"]}
    if len(basis) > 1:
        raise OcError(R.ENGINEERING_RECORD_INVALID, "simulated and measured runs cannot be pooled")
    complete = [
        (pair["base"]["value"], pair["head"]["value"])
        for pair in pairs.values()
        if pair.keys() == {"base", "head"}
        and all(row["outcome"] == "OK" and row["value"] is not None for row in pair.values())
    ]
    baseline = _median(Fraction(a) for a, _ in complete) if complete else None
    candidate = _median(Fraction(b) for _, b in complete) if complete else None
    paired = _median(Fraction(b - a, a) for a, b in complete) if complete else None
    state = "NO_DECISION"
    if (
        paired is not None
        and len(complete) >= protocol["min_pairs"]
        and len(complete) == len(pairs)
    ):
        allowed = Fraction(protocol["max_slowdown_ppm"], 1_000_000)
        state = "REGRESSION" if paired > allowed else "WITHIN_LIMIT"
    body = {
        "schema_version": "1.0",
        "protocol_digest": digest,
        "unit": protocol["unit"],
        "basis": next(iter(basis), None),
        "paired_attempts": len(pairs),
        "complete_pairs": len(complete),
        "base_median": str(baseline) if baseline is not None else None,
        "head_median": str(candidate) if candidate is not None else None,
        "median_paired_change": str(paired) if paired is not None else None,
        "status": state,
        "grants_approval": False,
    }
    out = body | {"report_digest": digest_object("engineering.performance_report", body)}
    validate(out, "v1/engineering/performance_report.schema.json")
    return out
