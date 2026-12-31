"""Compare one attempt with its source under a request fixed beforehand.

The label comes from what the receipts say was shared, never from what the
attempt was called. Nothing here runs a study, picks a seed or approves.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Context, Decimal
from enum import StrEnum
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import Outcome, parse_time
from oc.core.errors import OcError, Reason
from oc.core.schema import validate
from oc.manifest.findings import Findings
from oc.replication.protocol import (
    check_protocol,
    differences,
    protocol_digest,
    shared_dependencies,
)
from oc.replication.reasons import ReplicationReason as R

type Doc = Mapping[str, Any]

# Wide enough for every sum, difference and product of the contract's numbers.
_EXACT = Context(prec=130)


class Label(StrEnum):
    SAME_SOURCE_REPLAY = "SAME_SOURCE_REPLAY"
    ALTERNATIVE_IMPLEMENTATION = "ALTERNATIVE_IMPLEMENTATION"
    INDEPENDENT_RECOUNT = "INDEPENDENT_RECOUNT"
    FRESH_REPEAT = "FRESH_REPEAT"
    INDEPENDENT_REPLICATION = "INDEPENDENT_REPLICATION"


INDEPENDENT = (Label.INDEPENDENT_RECOUNT, Label.INDEPENDENT_REPLICATION)


def load(name: str, data: Any) -> dict[str, Any]:
    """Validate a replication record, including names that must not repeat."""
    validate(data, f"v1/replication/{name}.schema.json")
    for member in ("metrics", "tolerances"):
        names = [item["metric"] for item in data.get(member, ())]
        if len(names) != len(set(names)):
            raise OcError(Reason.DUPLICATE_ID, "a metric is repeated", where=f"/{member}")
    for member in ("frozen_at", "authorized_at", "expires", "started_at", "completed_at"):
        if data.get(member) is not None:
            parse_time(data[member], f"/{member}")
    return dict(data)


def record_digest(name: str, data: Doc) -> str:
    return digest_object(f"replication.{name}", dict(data))


def _disjoint(one: Doc, other: Doc, member: str) -> bool:
    """New only if both sides state what they used and share none of it."""
    left, right = set(one["data"][member]), set(other["data"][member])
    return bool(left) and bool(right) and not left & right


def operator_refs(operator: Doc) -> set[str]:
    return {operator["identity_ref"], operator["controller"]}


def separate_environment(original: Doc, first: Doc, environment: Doc) -> bool:
    controlled_by_source = operator_refs(original) | {first["controller"]}
    return (
        environment["controller"] not in controlled_by_source
        and environment["run_id"] != first["run_id"]
    )


def independence(source: Doc, attempt: Doc) -> dict[str, bool]:
    """What the attempt did not share with its source."""
    operator, original = attempt["operator"], source["operator"]
    environment, first = attempt["environment"], source["environment"]
    implementation = attempt["implementation"]
    return {
        # Two accounts, or an agent and its owner, are one person.
        "operator": operator["kind"] == "human"
        and operator_refs(operator).isdisjoint(operator_refs(original)),
        "environment": separate_environment(original, first, environment),
        "implementation": implementation["digest"] != source["implementation"]["digest"]
        and not implementation["derived_from_source"],
        "inputs": _disjoint(source, attempt, "inputs"),
        "seeds": _disjoint(source, attempt, "seeds"),
    }


def label(source: Doc, attempt: Doc) -> Label:
    """The strongest name these receipts support."""
    new = independence(source, attempt)
    shared = shared_dependencies(source, attempt)
    if attempt["data"]["basis"] == "recorded_output":
        shared_analysis = any(
            {"analysis", "oracle"} & (set(item["source_kinds"]) | set(item["attempt_kinds"]))
            for item in shared
        )
        if new["implementation"] and new["operator"] and new["environment"] and not shared_analysis:
            return Label.INDEPENDENT_RECOUNT
        if shared_analysis:
            return Label.SAME_SOURCE_REPLAY
    elif new["inputs"] or new["seeds"]:
        # The same program with other seeds may repeat the same errors.
        separate = new["inputs"] or new["implementation"]
        if (
            new["operator"]
            and new["environment"]
            and separate
            and not any(item["compromises_independence"] for item in shared)
        ):
            return Label.INDEPENDENT_REPLICATION
        return Label.FRESH_REPEAT
    if new["implementation"]:
        return Label.ALTERNATIVE_IMPLEMENTATION
    return Label.SAME_SOURCE_REPLAY


def _binding(source: Doc, request: Doc, attempt: Doc, f: Findings) -> None:
    if request["target"] != record_digest("attempt", source):
        f.fail("binding", R.REPLICATION_TARGET_MISMATCH, "source")
    if len({source["study"], request["study"], attempt["study"]}) != 1:
        f.fail("binding", R.REPLICATION_TARGET_MISMATCH, "study")
    if attempt["request_digest"] != record_digest("request", request):
        # Tolerances edited after the numbers were seen end up here.
        f.fail("binding", R.REPLICATION_REQUEST_CHANGED, request["request_id"])
    if request["frozen_at"] >= attempt["started_at"]:
        f.fail("binding", R.REPLICATION_FROZEN_LATE, "frozen_at")
    if request["frozen_at"] < source["completed_at"]:
        f.fail("binding", R.REPLICATION_TIME_INVALID, "request predates the source receipt")
    for name, item in (("source", source), ("attempt", attempt)):
        if item["started_at"] > item["completed_at"]:
            f.fail("binding", R.REPLICATION_TIME_INVALID, name)
    f.settle("binding")


def _plan(request: Doc, attempt: Doc, new: Mapping[str, bool], f: Findings) -> None:
    """Whether the attempt did what the request said."""
    planned, used = request["data"], attempt["data"]
    if planned["basis"] != used["basis"]:
        f.fail("plan", R.REPLICATION_PLAN_CHANGED, "basis")
    for member in ("inputs", "seeds"):
        if sorted(planned[member]) != sorted(used[member]):
            f.fail("plan", R.REPLICATION_PLAN_CHANGED, member)
    implementation = request["implementation"]
    if implementation["digest"] not in (None, attempt["implementation"]["digest"]):
        f.fail("plan", R.REPLICATION_PLAN_CHANGED, "implementation")
    if implementation["separate"] and not new["implementation"]:
        f.fail("plan", R.REPLICATION_PLAN_CHANGED, "separate implementation")
    if request["environment"]["independent"] and not new["environment"]:
        f.fail("plan", R.REPLICATION_PLAN_CHANGED, "independent environment")
    for member in ("ledger_digest", "planned"):
        if request["cases"][member] != attempt["cases"][member]:
            f.fail("plan", R.REPLICATION_PLAN_CHANGED, f"cases {member}")
    for deviation in attempt["deviations"]:
        f.unknown("deviations", R.REPLICATION_DEVIATION, deviation["what"], required=False)
    f.settle("plan")


def _people(source: Doc, request: Doc, attempt: Doc, allowed: Doc | None, f: Findings) -> None:
    operator = attempt["operator"]
    original = source["operator"]
    shared = not operator_refs(operator).isdisjoint(operator_refs(original))
    if shared and request["planned_label"] in INDEPENDENT:
        f.fail("operator", R.REPLICATION_SELF, operator["identity_ref"])
    if operator["identity_ref"] != request["operator"]:
        f.fail("operator", R.REPLICATION_OPERATOR_CHANGED, operator["identity_ref"])
    if operator["kind"] == "human" and operator["controller"] != operator["identity_ref"]:
        f.fail("operator", R.REPLICATION_OPERATOR_CHANGED, "controller")
    if original["kind"] == "human" and original["controller"] != original["identity_ref"]:
        f.fail("operator", R.REPLICATION_OPERATOR_CHANGED, "source controller")
    if request["owner_only"] and (
        operator["kind"] != "human" or operator["identity_ref"] != request["owner_ref"]
    ):
        f.fail("operator", R.REPLICATION_OWNER_ONLY, operator["identity_ref"])
    f.settle("operator")

    if allowed is None:
        f.unknown("authorization", R.REPLICATION_NOT_AUTHORIZED, "missing")
        return
    for problem, wrong in (
        ("another request", allowed["request_digest"] != record_digest("request", request)),
        ("not a person", allowed["kind"] != "human"),
        ("not the owner", allowed["authorized_by"] != request["owner_ref"]),
        ("before the request", allowed["authorized_at"] < request["frozen_at"]),
        (
            "after the start",
            allowed["authorized_at"] > attempt["started_at"]
            or request.get("protocol_digest") is not None
            and allowed["authorized_at"] == attempt["started_at"],
        ),
        (
            "expired",
            allowed["expires"] is not None and allowed["expires"] <= attempt["started_at"],
        ),
    ):
        if wrong:
            f.fail("authorization", R.REPLICATION_NOT_AUTHORIZED, problem)
    f.settle("authorization")


def _evidence(source: Doc, attempt: Doc, new: Mapping[str, bool], f: Findings) -> None:
    if (
        record_digest("attempt", source) == record_digest("attempt", attempt)
        or source["attempt_id"] == attempt["attempt_id"]
    ):
        f.fail("evidence", R.REPLICATION_SAME_RECEIPT, attempt["attempt_id"])
    if source["environment"]["run_id"] == attempt["environment"]["run_id"]:
        f.fail("evidence", R.REPLICATION_EVIDENCE_REUSED, "run_id")
    for digest in sorted(set(source["evidence"]) & set(attempt["evidence"])):
        f.fail("evidence", R.REPLICATION_EVIDENCE_REUSED, digest)
    output = source["data"]["output_digest"]
    if attempt["data"]["basis"] == "recorded_output":
        if output is None or attempt["data"]["output_digest"] != output:
            f.fail("evidence", R.REPLICATION_TARGET_MISMATCH, "recorded output")
    else:
        references = {
            item["digest"]
            for item in attempt.get("provenance", {}).get("dependencies", ())
            if item["kind"] == "source_output"
        }
        if references:
            f.fail("evidence", R.REPLICATION_EVIDENCE_REUSED, "declared source output")
        if new["inputs"] or new["seeds"]:
            original = {source["result_digest"], output, *source["evidence"]} - {None}
            for member, value in (
                ("result_digest", attempt["result_digest"]),
                ("output_digest", attempt["data"]["output_digest"]),
            ):
                if value in original:
                    f.unknown("evidence", R.REPLICATION_RESULT_IDENTICAL, member)
            if set(attempt["evidence"]) & ({source["result_digest"], output} - {None}):
                f.fail("evidence", R.REPLICATION_EVIDENCE_REUSED, "generated evidence")
    f.settle("evidence")


def _complete(name: str, item: Doc, code: R, f: Findings) -> bool:
    cases = item["cases"]
    settled = cases["completed"] + cases["failed"] + cases["excluded"] + len(cases["missing"])
    if settled != cases["planned"] or len(set(cases["missing"])) != len(cases["missing"]):
        f.fail("cases", R.REPLICATION_CASES_INCONSISTENT, name)
        return False
    whole = (
        item["state"] == "COMPLETED"
        and item["ci_conclusion"] in ("success", None)
        and item["result_digest"] is not None
        and cases["completed"] > 0
        and not cases["failed"]
        and not cases["missing"]
    )
    if not whole:
        f.fail("cases", code, name)
    return whole


def _metrics(source: Doc, request: Doc, attempt: Doc, f: Findings) -> list[dict[str, Any]]:
    """Every planned metric with its exact difference, whether or not it is within the limit."""
    left, right = ({m["metric"]: m for m in item["metrics"]} for item in (source, attempt))
    frozen = not any(
        item.check in ("binding", "authorization", "protocol") and item.outcome is not Outcome.PASS
        for item in f.items
    )
    found = []
    for rule in request["tolerances"]:
        name = rule["metric"]
        one, other = left.get(name), right.get(name)
        delta = within = None
        if one is None or other is None:
            f.unknown("metrics", R.REPLICATION_METRIC_MISSING, name)
        elif {one["unit"], other["unit"]} != {rule["unit"]}:
            f.fail("metrics", R.REPLICATION_UNIT_CHANGED, name)
        else:
            value = Decimal(one["value"])
            difference = _EXACT.subtract(Decimal(other["value"]), value)
            delta = format(difference, "f")
            if frozen:
                limit = Decimal(rule["limit"])
                if rule["kind"] == "relative":
                    limit = _EXACT.multiply(limit, _EXACT.abs(value))
                elif rule["kind"] == "exact":
                    limit = Decimal(0)
                within = _EXACT.abs(difference) <= limit
        found.append(
            {
                "metric": name,
                "unit": rule["unit"],
                "source": one["value"] if one else None,
                "attempt": other["value"] if other else None,
                "delta": delta,
                "tolerance": {"kind": rule["kind"], "limit": rule["limit"]},
                "within": within,
            }
        )
    f.settle("metrics")
    return found


def _limitations(source: Doc, attempt: Doc, new: Mapping[str, bool]) -> list[str]:
    """What a reader has to know before relying on the comparison."""
    found = []
    for name, separate in new.items():
        stated = name not in ("inputs", "seeds") or (source["data"][name] and attempt["data"][name])
        if not separate:
            found.append(f"shared {name}" if stated else f"{name} not recorded on both sides")
    if attempt["operator"]["kind"] != "human":
        found.append("not operated by a person")
    if attempt["cases"]["excluded"] or source["cases"]["excluded"]:
        found.append("excluded cases")
    if attempt["deviations"]:
        found.append("deviations from the request")
    if source["conclusion"] is None or attempt["conclusion"] is None:
        found.append("no conclusion to compare")
    return found


def _next(outcome: str, earned: Label, people: list[str]) -> dict[str, Any]:
    role, task = {
        "AGREES": ("verifier", "decide whether this report may be called a replication"),
        "DISAGREES": ("scientific_reviewer", "examine why the attempt and its source differ"),
        "INCOMPLETE": ("operator", "record why cases are missing before any new attempt"),
        "NOT_EVALUABLE": ("scientific_reviewer", "resolve the findings that block the comparison"),
    }[outcome]
    if outcome == "AGREES" and earned is not Label.INDEPENDENT_REPLICATION:
        task = "record what was repeated; this report cannot be called a replication"
    return {"role": role, "task": task, "must_not_be": [] if role == "operator" else people}


def receipt_links(receipt: Doc) -> dict[str, Any]:
    """The receipt fields needed for lineage and an independent review."""
    return {
        "operator": dict(receipt["operator"]),
        "environment": dict(receipt["environment"]),
        "completed_at": receipt["completed_at"],
        "result_digest": receipt["result_digest"],
        "output_digest": receipt["data"]["output_digest"],
        "evidence": sorted(set(receipt["evidence"])),
    }


def compare(
    source: Any, request: Any, attempt: Any, authorization: Any = None, *, protocol: Any = None
) -> dict[str, Any]:
    """A discrepancy report. It never says that a replication is confirmed."""
    source, attempt = load("attempt", source), load("attempt", attempt)
    request = load("request", request)
    allowed = load("authorization", authorization) if authorization is not None else None
    f, new, earned = Findings(), independence(source, attempt), label(source, attempt)

    _binding(source, request, attempt, f)
    _plan(request, attempt, new, f)
    _people(source, request, attempt, allowed, f)
    registered = check_protocol(source, request, attempt, protocol, f)
    shared = shared_dependencies(source, attempt)
    if request["planned_label"] == Label.INDEPENDENT_REPLICATION:
        for dependency in shared:
            if dependency["compromises_independence"]:
                f.fail("independence", R.REPLICATION_SHARED_DEPENDENCY, dependency["digest"])
    _evidence(source, attempt, new, f)
    whole = _complete("source", source, R.REPLICATION_SOURCE_INCOMPLETE, f)
    finished = _complete("attempt", attempt, R.REPLICATION_INCOMPLETE, f)
    if whole and finished:
        f.settle("cases")
    metrics = _metrics(source, request, attempt, f)
    if earned != request["planned_label"]:
        f.fail("label", R.REPLICATION_LABEL_NOT_EARNED, request["planned_label"])
    f.settle("label")

    conclusions = (source["conclusion"], attempt["conclusion"])
    same = None if None in conclusions else conclusions[0] == conclusions[1]
    if same is None:
        f.unknown("conclusion", R.REPLICATION_CONCLUSION_MISSING, "scientific conclusion")
    if not finished:
        outcome = "INCOMPLETE"
    elif f.verdict is not Outcome.PASS:
        outcome = "NOT_EVALUABLE"
    elif same is not False and all(item["within"] for item in metrics):
        outcome = "AGREES"
    else:
        outcome = "DISAGREES"

    people = sorted(
        operator_refs(source["operator"])
        | operator_refs(attempt["operator"])
        | {item["environment"]["controller"] for item in (source, attempt)}
    )
    planned = {rule["metric"] for rule in request["tolerances"]}
    measured = {item["metric"] for item in attempt["metrics"]}
    body = {
        "schema_version": "1.0",
        "study": source["study"],
        "attempt_id": attempt["attempt_id"],
        "source_digest": record_digest("attempt", source),
        "request_digest": record_digest("request", request),
        "attempt_digest": record_digest("attempt", attempt),
        "authorization_digest": record_digest("authorization", allowed) if allowed else None,
        "lineage": {"source": receipt_links(source), "attempt": receipt_links(attempt)},
        "planned_label": request["planned_label"],
        "label": earned.value,
        "independence": new,
        "outcome": outcome,
        "metrics": metrics,
        "conclusion": {"source": conclusions[0], "attempt": conclusions[1], "same": same},
        "cases": {k: v for k, v in attempt["cases"].items() if k != "ledger_digest"},
        "deviations": attempt["deviations"],
        "limitations": _limitations(source, attempt, new),
        "unplanned_metrics": sorted(measured - planned),
        "ci_conclusion": attempt["ci_conclusion"],
        "evidence_locator": request["evidence_locator"],
        "next_reviewer": _next(outcome, earned, people),
        "findings": f.to_list(),
        "verdict": f.verdict.value,
    }
    if (
        registered is not None
        or request.get("protocol_digest")
        or any("provenance" in item for item in (source, attempt))
    ):
        body["assurance"] = {
            "protocol_digest": protocol_digest(registered) if registered is not None else None,
            "provenance_complete": all("provenance" in item for item in (source, attempt)),
            "shared_dependencies": shared,
            "differences": differences(source, attempt),
        }
    report = body | {"report_digest": record_digest("report", body)}
    validate(report, "v1/replication/report.schema.json")
    return report
