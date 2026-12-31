"""Commit a decision rule before outcomes and compare it with its study plan."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import parse_time
from oc.core.schema import validate
from oc.design.cases import load_plan, plan_digest
from oc.design.review import registration, review
from oc.manifest.findings import Findings
from oc.statistics.reasons import StatisticsReason as R

CONTRACT = "v1/statistics/rule_commitment.schema.json"
SCOPE = (
    "study",
    "metric",
    "unit",
    "claim",
    "allocation",
    "unit_of_analysis",
    "error_source",
    "confidence",
    "family",
    "target_half_width",
)


def rule_specification(request: Mapping[str, Any]) -> dict[str, Any]:
    """The planned parts of an analysis that can be pinned without observing data."""
    rule, data = request["rule"], request["data"]
    return (
        {key: request[key] for key in SCOPE}
        | {
            "schema_version": "1.0",
            "data_kind": data["kind"],
            "arm_order": [arm["name"] for arm in data["arms"]],
            "block_bounds": data["bounds"],
            "decision": {key: rule[key] for key in ("id", "supported_if", "refuted_if")},
        }
        | ({"dependence": data["dependence"]} if "dependence" in data else {})
        | ({"planned_units": request["planned_units"]} if "planned_units" in request else {})
    )


def rule_commitment(specification: Mapping[str, Any]) -> str:
    validate(specification, CONTRACT)
    return digest_object("statistics.rule_commitment", specification)


def check_execution(
    request: Mapping[str, Any], record: Mapping[str, Any], findings: Findings
) -> str:
    """Audit a supplied fixed-sample run record against the exact registered analysis."""
    validate(record, "v1/statistics/execution.schema.json")
    rule = request["rule"]
    observed = parse_time(record["observed_at"], "observed_at")
    if rule is None or (
        record["analysis_digest"] != digest_object("statistics.analysis", request)
        or record["plan_digest"] != rule["plan_digest"]
        or observed != parse_time(rule["observed_at"], "observed_at")
    ):
        findings.fail("execution", R.STATISTICS_PLAN_MISMATCH, "execution identity")
    if "planned_units" not in request:
        findings.unknown("execution", R.STATISTICS_PLAN_UNVERIFIED, "planned_units")
    if record["interim_looks"] or record["stopped_by"] == "outcome":
        findings.fail(
            "execution", R.STATISTICS_STOPPING_UNVERIFIED, "interim or outcome-dependent stop"
        )
    elif record["stopped_by"] != "fixed_target":
        findings.unknown("execution", R.STATISTICS_STOPPING_UNVERIFIED, "fixed target in doubt")
    findings.settle("execution")
    return digest_object("statistics.execution", record)


def check_registration(
    request: Mapping[str, Any],
    plan: Mapping[str, Any],
    records: Sequence[Mapping[str, Any]],
    commitment: str | None,
    findings: Findings,
) -> None:
    """Tie the rule to the exact plan and its recorded preregistration history."""
    plan = load_plan(plan)
    validate(
        {"schema_version": "1.0", "records": list(records)}, "v1/design/registrations.schema.json"
    )
    rule = request["rule"]
    if rule is None or rule["plan_digest"] is None:
        findings.unknown("registration", R.STATISTICS_PLAN_UNVERIFIED, "plan_digest")
        return
    if plan["study"] != request["study"] or plan_digest(plan) != rule["plan_digest"]:
        findings.fail("registration", R.STATISTICS_PLAN_MISMATCH, "plan_digest")
        return
    expected_source = plan["uncertainty"]["source"]
    expected_source = "enumeration" if expected_source == "none" else expected_source
    expected_scope = {
        "allocation": plan["allocation"]["method"],
        "unit": plan["estimand"]["unit"],
        "population": plan["estimand"]["population"],
        "frame": plan["estimand"]["frame"],
        "observation": plan["unit"]["observation"],
        "clustered_by": plan["unit"]["clustered_by"],
        "error_source": expected_source,
    }
    scope = {
        "allocation": request["allocation"],
        "unit": request["unit"],
        "population": request["claim"]["population"],
        "frame": request["observed"]["frame"],
        **request["unit_of_analysis"],
        "error_source": request["error_source"],
    }
    if scope != expected_scope or not _matches_precision(request, plan):
        findings.fail("registration", R.STATISTICS_PLAN_MISMATCH, "analysis scope")
        return
    expected = plan.get("analysis_rules", {}).get(rule["id"])
    if expected is None:
        findings.unknown("registration", R.STATISTICS_PLAN_UNVERIFIED, "analysis_rules")
        return
    if expected != commitment:
        findings.fail("registration", R.STATISTICS_RULE_CHANGED, rule["id"])
        return
    stopping = plan["stopping"]
    if stopping["kind"] != "fixed" or stopping["interim_looks"] or stopping["outcome_dependent"]:
        findings.unknown("registration", R.STATISTICS_STOPPING_UNVERIFIED, "fixed-sample method")
        return
    result = review(plan, records)
    if result["verdict"] == "FAIL":
        findings.fail("registration", R.STATISTICS_PLAN_UNVERIFIED, "design review failed")
        return
    current = registration(plan, records)
    if (
        result["supports"] != "confirmation"
        or current is None
        or current["first_result_at"] is None
        or rule["frozen_at"] is None
    ):
        findings.unknown("registration", R.STATISTICS_PLAN_UNVERIFIED, "confirmation history")
    elif (
        rule["frozen_at"] != current["registered_at"]
        or rule["observed_at"] < current["first_result_at"]
    ):
        findings.fail("registration", R.STATISTICS_PLAN_MISMATCH, "recorded times")
    else:
        findings.ok("registration")


def _matches_precision(request: Mapping[str, Any], plan: Mapping[str, Any]) -> bool:
    family, planned = request["family"], plan["multiplicity"]
    if (family["size"], family["correction"]) != (planned["family_size"], planned["correction"]):
        return False
    for submitted, pinned in (
        (request["confidence"], plan["uncertainty"]["confidence"]),
        (request["target_half_width"], plan["size"]["target_half_width"]),
    ):
        if (None if submitted is None else Decimal(submitted)) != (
            None if pinned is None else Decimal(pinned)
        ):
            return False
    return True
