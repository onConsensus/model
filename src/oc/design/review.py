"""Design rules, amendments and the checklist before a study may start.

A review reports what a plan allows. It authorizes nothing: whether a study
runs is a person's decision, recorded elsewhere.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from itertools import pairwise
from typing import Any

from oc.core.contracts import Outcome, parse_time
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.design.cases import case_ledger, plan_digest
from oc.design.reasons import DesignReason as R
from oc.manifest.findings import Findings

CONFIRMING = ("confirmatory", "replication")
# Members that describe the version itself rather than the study.
_BOOKKEEPING = frozenset({"schema_version", "version", "supersedes"})

type Records = Sequence[Mapping[str, Any]]


def registration(plan: Mapping[str, Any], records: Records) -> Mapping[str, Any] | None:
    """The record of exactly this plan. Another version's record does not count."""
    digest = plan_digest(plan)
    return min(
        (
            record
            for record in records
            if (record["study"], record["version"], record["plan_digest"])
            == (plan["study"], plan["version"], digest)
        ),
        key=lambda record: str(record["registered_at"]),
        default=None,
    )


def first_outcome(record: Mapping[str, Any]) -> str | None:
    """A look at an outcome can precede the first formal result."""
    times: list[str] = [
        record[key] for key in ("first_result_at", "first_outcome_access_at") if record.get(key)
    ]
    for time in times:
        parse_time(time, "outcome access")
    return min(times, default=None)


def _result_seen(records: Records, current: Mapping[str, Any] | None) -> bool:
    return any(
        (seen := first_outcome(row)) is not None
        and (current is None or seen <= current["registered_at"])
        for row in records
    )


def _lineage(
    plan: Mapping[str, Any], records: Records, current: Mapping[str, Any] | None, f: Findings
) -> None:
    """Check predecessor evidence separately from holdout reuse."""
    confirming = plan["class"] in CONFIRMING
    study, version, declared = plan["study"], plan["version"], plan["supersedes"]
    digest = plan_digest(plan)
    same_version = [row for row in records if (row["study"], row["version"]) == (study, version)]
    if any(row["plan_digest"] != digest or (current and row != current) for row in same_version):
        f.fail("registration", R.DESIGN_REGISTRATION_CONFLICT, study, required=confirming)
    if version == 1 and declared is None:
        return
    if declared is None or declared["version"] != version - 1 or declared["digest"] == digest:
        f.fail("lineage", R.DESIGN_PREDECESSOR_MISMATCH, "supersedes", required=confirming)
        return

    older = [row for row in records if row["study"] == study and row["version"] < version]
    predecessor = [row for row in older if row["version"] == declared["version"]]
    if not predecessor:
        f.unknown("lineage", R.DESIGN_PREDECESSOR_UNREGISTERED, "supersedes", required=confirming)
    elif any(
        row["plan_digest"] != declared["digest"]
        or row != predecessor[0]
        or (current is not None and row["registered_at"] > current["registered_at"])
        for row in predecessor
    ):
        f.fail("lineage", R.DESIGN_PREDECESSOR_MISMATCH, "supersedes", required=confirming)
    elif len({row["version"] for row in older}) < version - 1:
        f.unknown("lineage", R.DESIGN_PREDECESSOR_UNREGISTERED, "history", required=confirming)
    revisions = {row["version"]: row for row in older}
    if any(row != revisions[row["version"]] for row in older) or any(
        earlier["registered_at"] >= later["registered_at"]
        for earlier, later in pairwise(revisions[key] for key in sorted(revisions))
    ):
        f.fail("lineage", R.DESIGN_PREDECESSOR_MISMATCH, "history", required=confirming)
    if _result_seen(older, current):
        f.fail("lineage", R.DESIGN_AMENDED_AFTER_RESULT, "class", required=confirming)
    f.settle("lineage")


def _hypothesis(plan: Mapping[str, Any], f: Findings) -> None:
    confirming = plan["class"] in CONFIRMING
    for member in ("null", "refuted_by"):
        if plan["hypothesis"][member] is None:
            f.fail("hypothesis", R.DESIGN_HYPOTHESIS_INCOMPLETE, member, required=confirming)
    treatments, baseline = plan["treatments"], plan["baseline"]
    if plan["contrasts"] and (baseline is None or baseline not in treatments):
        f.fail("baseline", R.DESIGN_BASELINE_MISSING, str(baseline))
    if confirming and not any(e["role"] == "primary" for e in plan["endpoints"]):
        f.fail("endpoints", R.DESIGN_ENDPOINT_MISSING, "primary")
    if not any(control["kind"] == "negative" for control in plan["controls"]):
        f.fail("controls", R.DESIGN_CONTROL_MISSING, "negative", required=confirming)
    if plan["class"] == "replication" and plan["replicates"] is None:
        f.fail("replication", R.DESIGN_REPLICATION_TARGET_MISSING, "replicates")
    for check in ("hypothesis", "baseline", "endpoints", "controls"):
        f.settle(check)


def _structure(plan: Mapping[str, Any], f: Findings) -> None:
    allocation, unit, repeats = plan["allocation"], plan["unit"], plan["repeats"]
    uncertainty = plan["uncertainty"]
    if allocation["method"] == "randomized" and allocation["seed_rule"] is None:
        f.fail("allocation", R.DESIGN_ALLOCATION_UNSPECIFIED, "seed_rule")
    dependent = unit["experimental"] != unit["observation"] or (
        repeats["per_case"] > 1 and (not repeats["independent"] or repeats["seeds"] == "shared")
    )
    if dependent and unit["clustered_by"] is None:
        f.fail("dependence", R.DESIGN_DEPENDENCE_IGNORED, "unit")
    if uncertainty["source"] != "none" and uncertainty["clustered_by"] != unit["clustered_by"]:
        f.fail("dependence", R.DESIGN_DEPENDENCE_IGNORED, "uncertainty")
    f.settle("allocation")
    f.settle("dependence")


def _fraction(value: str | None) -> bool:
    return value is not None and 0 < Decimal(value) < 1


def _positive(value: str | None) -> bool:
    return value is not None and Decimal(value) > 0


def _size(plan: Mapping[str, Any], f: Findings) -> None:
    size, uncertainty = plan["size"], plan["uncertainty"]
    basis, sampled = size["basis"], plan["cases"]["kind"] == "sample"
    if basis == "enumeration":
        if sampled or size["power_not_applicable"] is None:
            f.fail("size", R.DESIGN_SIZE_UNJUSTIFIED, "power_not_applicable")
    elif basis == "power":
        if not (
            _fraction(size["alpha"])
            and _fraction(size["power"])
            and _positive(size["smallest_effect"])
        ):
            f.fail("size", R.DESIGN_SIZE_UNJUSTIFIED, "power")
    elif not (_positive(size["target_half_width"]) and _fraction(uncertainty["confidence"])):
        f.fail("size", R.DESIGN_SIZE_UNJUSTIFIED, "precision")
    # A complete enumeration has no sampling error; a sample always has some error.
    stated = uncertainty["source"] != "none"
    if stated != sampled:
        f.fail("uncertainty", R.DESIGN_UNCERTAINTY_MISMATCH, uncertainty["source"])
    elif stated and (uncertainty["method"] is None or not _fraction(uncertainty["confidence"])):
        f.fail("uncertainty", R.DESIGN_UNCERTAINTY_MISMATCH, "method")
    f.settle("size")
    f.settle("uncertainty")


def comparisons(plan: Mapping[str, Any]) -> int:
    """Confirmatory comparisons: every primary endpoint for every contrast."""
    primary = sum(endpoint["role"] == "primary" for endpoint in plan["endpoints"])
    return int(primary * max(1, plan["contrasts"]))


def _multiplicity(plan: Mapping[str, Any], f: Findings) -> None:
    rule, count = plan["multiplicity"], comparisons(plan)
    if rule["family_size"] < count:
        f.fail("multiplicity", R.DESIGN_MULTIPLICITY_INCOMPLETE, f"{count} comparisons")
    if count > 1 and plan["uncertainty"]["source"] != "none" and rule["correction"] == "none":
        f.fail("multiplicity", R.DESIGN_MULTIPLICITY_UNCORRECTED, f"{count} comparisons")
    f.settle("multiplicity")


def _timing(plan: Mapping[str, Any], records: Records, f: Findings) -> None:
    confirming = plan["class"] in CONFIRMING
    stopping, record = plan["stopping"], registration(plan, records)
    looks = stopping["interim_looks"] > 0 or stopping["outcome_dependent"]
    if looks and stopping["adjustment"] is None:
        f.fail("stopping", R.DESIGN_STOPPING_OUTCOME_DEPENDENT, "adjustment")
    if stopping["kind"] == "fixed" and looks:
        f.fail("stopping", R.DESIGN_STOPPING_OUTCOME_DEPENDENT, "kind")
    for exclusion in plan["exclusions"]:
        if exclusion["uses_outcome"]:
            f.fail("exclusions", R.DESIGN_EXCLUSION_OUTCOME_DEPENDENT, exclusion["id"])

    if record is None:
        f.unknown("registration", R.DESIGN_UNREGISTERED, plan["study"], required=confirming)
    else:
        parse_time(record["registered_at"], "registered_at")
        if (seen := first_outcome(record)) is not None and seen <= record["registered_at"]:
            f.fail("registration", R.DESIGN_POST_HOC, "outcome access", required=confirming)
    _lineage(plan, records, record, f)
    exposure = plan["exposure"]
    if exposure["data"] == "scored":
        f.fail("exposure", R.DESIGN_POST_HOC, "data", required=confirming)
    elif exposure["data"] == "partly_scored":
        f.unknown("exposure", R.DESIGN_PARTLY_EXPOSED, "data", required=False)
    digest = plan_digest(plan)
    used = {
        holdout
        for other in records
        if other["plan_digest"] != digest and first_outcome(other) is not None
        for holdout in other["holdouts"]
    }
    for holdout in exposure["holdouts"]:
        if holdout["scored_by"] or holdout["id"] in used:
            f.fail("holdouts", R.DESIGN_HOLDOUT_REUSED, holdout["id"], required=confirming)
    for check in ("stopping", "exclusions", "registration", "exposure", "holdouts"):
        f.settle(check)


def review(plan: Mapping[str, Any], records: Records = ()) -> dict[str, Any]:
    """Apply every design rule. `records` tell when this and other plans were registered."""
    findings = Findings()
    _hypothesis(plan, findings)
    _structure(plan, findings)
    _size(plan, findings)
    _multiplicity(plan, findings)
    _timing(plan, records, findings)
    try:
        case_ledger(plan)
        findings.ok("cases")
    except OcError as error:
        findings.refused("cases", error)
    verdict = findings.verdict
    if plan["class"] == "exploratory":
        supports = "exploration"
    elif plan["class"] in CONFIRMING and verdict is Outcome.PASS:
        supports = "confirmation"
    else:
        supports = "description"
    report = {
        "schema_version": "1.0",
        "study": plan["study"],
        "plan_version": plan["version"],
        "plan_digest": plan_digest(plan),
        "class": plan["class"],
        "supports": supports,
        "causal_effect_identified": plan["allocation"]["method"] != "observational"
        and verdict is Outcome.PASS,
        "comparisons": comparisons(plan),
        "findings": findings.to_list(),
        "verdict": verdict.value,
        "authorizes_execution": False,
    }
    validate(report, "v1/design/review.schema.json")
    return report


def amend(
    before: Mapping[str, Any], after: Mapping[str, Any], records: Records = ()
) -> dict[str, Any]:
    """Compare two versions. A registered plan only changes by way of a new version."""
    findings = Findings()
    changed = sorted(
        k
        for k in before.keys() | after.keys()
        if k not in _BOOKKEEPING and before.get(k) != after.get(k)
    )
    digest = plan_digest(before)
    if before["study"] != after["study"]:
        findings.fail("study", R.DESIGN_STUDY_MISMATCH, after["study"])
    record = registration(before, records)
    if record is None:
        findings.unknown("registration", R.DESIGN_UNREGISTERED, before["study"], required=False)
    # A second version is held to the rules even if the first one's record is not at hand.
    if digest != plan_digest(after) and (record or after["version"] != before["version"]):
        if after["version"] != before["version"] + 1:
            findings.fail("version", R.DESIGN_VERSION_NOT_INCREASED, str(after["version"]))
        declared = after["supersedes"]
        if declared is None or (declared["version"], declared["digest"]) != (
            before["version"],
            digest,
        ):
            findings.fail("supersedes", R.DESIGN_PREDECESSOR_MISMATCH, "supersedes")
        listed = set(declared["changes"]) if declared else set()
        for name in sorted(listed ^ set(changed)):
            findings.fail("changes", R.DESIGN_CHANGE_UNDECLARED, name)
        # Results seen before the amendment can have shaped it.
        later = registration(after, records)
        older = [
            row
            for row in records
            if row["study"] == before["study"] and row["version"] <= before["version"]
        ]
        if _result_seen(older, later) and after["class"] in CONFIRMING:
            findings.fail("timing", R.DESIGN_AMENDED_AFTER_RESULT, "class")
        elif record is None and later is not None and after["class"] in CONFIRMING:
            findings.unknown("timing", R.DESIGN_PREDECESSOR_UNREGISTERED, "supersedes")
    for check in ("study", "version", "supersedes", "changes", "timing"):
        findings.settle(check)
    report = {
        "schema_version": "1.0",
        "study": after["study"],
        "before": {"version": before["version"], "digest": digest},
        "after": {"version": after["version"], "digest": plan_digest(after)},
        "changed": changed,
        "findings": findings.to_list(),
        "verdict": findings.verdict.value,
    }
    validate(report, "v1/design/amendment.schema.json")
    return report


_PERSON = (
    "Read the prose of the plan and confirm that the structured members match it",
    "Settle rights for every input",
    "Approve the compute ceiling",
    "Merge the registration before any planned case runs",
    "Start the run",
)


def checklist(plan: Mapping[str, Any], records: Records = ()) -> dict[str, Any]:
    """What is left before a run. Automated steps can be done; a person's never are."""
    report = review(plan, records)
    try:
        ledger = case_ledger(plan)["ledger_digest"]
        problem = []
    except OcError as error:
        ledger, problem = None, [str(error.code)]
    state = {"PASS": "DONE", "FAIL": "BLOCKED", "UNKNOWN": "OPEN"}[report["verdict"]]
    codes = sorted({i["code"] for i in report["findings"] if i["code"] and i["required"]})
    items: list[dict[str, Any]] = [
        {"step": "Design review", "by": "check", "state": state, "codes": codes},
        {
            "step": "Freeze the case ledger",
            "by": "check",
            "state": "DONE" if ledger else "BLOCKED",
            "codes": problem,
        },
        *({"step": step, "by": "person", "state": "OPEN", "codes": []} for step in _PERSON),
    ]
    result = {
        "schema_version": "1.0",
        "study": plan["study"],
        "plan_digest": report["plan_digest"],
        "ledger_digest": ledger,
        "items": items,
        "ready_for_owner": all(i["state"] == "DONE" for i in items if i["by"] == "check"),
        "dispatches": False,
    }
    validate(result, "v1/design/checklist.schema.json")
    return result
