"""Compare repairs and write the memo that the owner decides on.

An option is proposed only if every check passes. Missing evidence never counts
in its favour, and adaptation is blocked by it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import SCHEMA_VERSION, parse_time
from oc.core.errors import OcError
from oc.core.interfaces import ReviewRegistry
from oc.evaluation.stats import MILLION, rate
from oc.gap.analysis import (
    REPAIRS,
    UNATTRIBUTED,
    USES,
    check_seal,
    load_document,
    seal,
)  # fmt: skip
from oc.gap.reasons import GapReason as R
from oc.qualification.documents import check_seal as check_qualification

EXPENSIVE = frozenset({"runtime_upgrade", "model_adaptation"})
SCOPE = "investment_scope"


@dataclass(slots=True)
class _Option:
    data: Mapping[str, Any]
    checks: list[dict[str, Any]] = field(default_factory=list)
    total: int | None = None
    cash: int | None = None
    per_task: int | None = None
    per_task_high: int | None = None

    def add(self, check: str, holds: bool | None, code: R) -> None:
        outcome = "UNKNOWN" if holds is None else "PASS" if holds else "FAIL"
        self.checks.append(
            {"check": check, "outcome": outcome, "reason_codes": [] if holds else [code.value]}
        )

    def outcome(self) -> str:
        found = {item["outcome"] for item in self.checks}
        return "BLOCKED" if "FAIL" in found else "PENDING" if "UNKNOWN" in found else "AVAILABLE"

    def failed(self, *codes: R) -> bool:
        return any(
            item["outcome"] == "FAIL" and set(item["reason_codes"]) & set(codes)
            for item in self.checks
        )

    def row(self) -> dict[str, Any]:
        return {
            "option_id": self.data["option_id"],
            "kind": self.data["kind"],
            "outcome": self.outcome(),
            "checks": self.checks,
            "total_microusd": self.total,
            "cash_microusd": self.cash,
            "cost_per_additional_task_microusd": self.per_task,
            "cost_per_additional_task_high_microusd": self.per_task_high,
            "counterevidence": self.data["counterevidence"],
            "rollback_owner_ref": self.data["rollback_owner_ref"],
        }


def _measured(option: Mapping[str, Any]) -> bool:
    result = option["result"]
    return (
        result is not None
        and result["basis"] == "MEASURED"
        and result["comparison_digest"] is not None
    )


def _check_rights(option: _Option) -> None:
    needed = USES.get(option.data["kind"], ())
    # A use beyond the usual ones needs permission too, once the plan names it.
    held: dict[str, list[Mapping[str, Any]]] = {action.value: [] for action in needed}
    for item in option.data["rights"]:
        held.setdefault(item["action"], []).append(item)
    if any(item["result"] == "DENY" for items in held.values() for item in items):
        option.add("rights", False, R.GAP_RIGHTS_DENIED)
        return
    known = all(
        items and all(i["result"] == "ALLOW" and i["decision_digest"] is not None for i in items)
        for items in held.values()
    )
    option.add("rights", known, R.GAP_RIGHTS_UNKNOWN)


def _check_cost(option: _Option, plan: Mapping[str, Any]) -> None:
    data = option.data
    if data["one_time_microusd"] is not None and data["monthly_microusd"] is not None:
        option.cash = data["one_time_microusd"] + data["monthly_microusd"] * plan["horizon_months"]
    minutes, price = data["person_minutes"], plan["minute_microusd"]
    if option.cash is not None and minutes is not None and (price is not None or minutes == 0):
        option.total = option.cash + minutes * (price or 0)
    option.add("cost", True if option.total is not None else None, R.GAP_COST_UNKNOWN)
    if option.cash is None:
        option.add("budget", None, R.GAP_COST_UNKNOWN)
    else:
        option.add("budget", option.cash <= plan["budget_microusd"], R.GAP_OVER_BUDGET)


def _per_task(total: int, tasks: int, gain_ppm: int) -> int | None:
    """Cost for each additional verified task, rounded up."""
    gained = tasks * gain_ppm
    return -(-total * MILLION // gained) if gained > 0 else None


def _check_gain(option: _Option, plan: Mapping[str, Any]) -> None:
    result = option.data["result"]
    if not _measured(option.data):
        adaptation = option.data["kind"] == "model_adaptation"
        code = R.GAP_BASELINE_MISSING if adaptation else R.GAP_NOT_MEASURED
        option.add("comparison", False if adaptation else None, code)
        return
    option.add("comparison", True, R.GAP_NOT_MEASURED)
    try:
        before = rate(result["baseline_verified"], result["tasks"])
        after = rate(result["option_verified"], result["tasks"])
    except ValueError as error:
        raise OcError(R.GAP_DOCUMENT_INVALID, "more verified tasks than tasks") from error
    gained = result["option_verified"] - result["baseline_verified"]
    if gained <= 0:
        option.add("gain", False, R.GAP_NO_GAIN)
        return
    # The least gain that both intervals allow. It is stricter than a paired test.
    low = (after["low_ppm"] or 0) - (before["high_ppm"] or 0)
    option.add("gain", True if low > 0 else None, R.GAP_GAIN_UNCERTAIN)
    if option.total is None:
        return
    tasks = plan["tasks_per_month"] * plan["horizon_months"]
    option.per_task = _per_task(option.total, tasks, gained * MILLION // result["tasks"])
    option.per_task_high = _per_task(option.total, tasks, low)
    value = plan["value_per_verified_task_microusd"]
    if option.per_task is None:
        option.add("value", False, R.GAP_NO_GAIN)  # no task, so nothing is gained
    elif value is None:
        option.add("value", None, R.GAP_VALUE_UNKNOWN)
    elif option.per_task > value:
        option.add("value", False, R.GAP_NEGATIVE_CASE)
    else:
        sure = option.per_task_high is not None and option.per_task_high <= value
        option.add("value", True if sure else None, R.GAP_GAIN_UNCERTAIN)


def _check_cheaper(option: _Option, plan: Mapping[str, Any]) -> None:
    """Before an expensive repair, every cheaper kind for its stages was measured."""
    order = list(REPAIRS)
    kind = option.data["kind"]
    tried = all(
        any(
            other["kind"] == cheaper and stage in other["stages"] and _measured(other)
            for other in plan["options"]
        )
        for stage in option.data["stages"]
        for cheaper in order[: order.index(kind)]
        if stage in REPAIRS[cheaper]
    )
    option.add("cheaper_repairs", tried, R.GAP_CHEAPER_UNTRIED)


def _assess(
    data: Mapping[str, Any], analysis: Mapping[str, Any], plan: Mapping[str, Any], evaluated: bool
) -> _Option:
    option = _Option(data)
    kind, stages = data["kind"], set(data["stages"])
    if kind == "private_storage":
        # It improves no result, so it is judged on permission and cost only.
        clean = data["sanitization_digest"] is not None
        option.add("sanitized", True if clean else None, R.GAP_NOT_SANITIZED)
    else:
        repeated = {item["stage"] for item in analysis["clusters"] if item["repeated"]}
        option.add("repair", bool(stages) and stages <= REPAIRS[kind], R.GAP_WRONG_REPAIR)
        option.add("gap", bool(stages) and stages <= repeated, R.GAP_NO_SUCH_GAP)
        measured = analysis["basis"] == "MEASURED"
        option.add("gap.measured", True if measured else None, R.GAP_NOT_MEASURED)
        if kind in EXPENSIVE:
            _check_cheaper(option, plan)
        if kind == "model_adaptation":
            option.add("qualification", evaluated, R.GAP_NOT_QUALIFIED)
    _check_rights(option)
    _check_cost(option, plan)
    if kind != "private_storage":
        _check_gain(option, plan)
    option.add(
        "counterevidence", True if data["counterevidence"] else None, R.GAP_NO_COUNTEREVIDENCE
    )
    owner = data["rollback_owner_ref"] is not None
    option.add("rollback_owner", True if owner else None, R.GAP_ROLLBACK_OWNER_MISSING)
    return option


def _standing(kind: str, outcome: str = "AVAILABLE", *codes: R) -> dict[str, Any]:
    """An option that every memo offers, whatever the plan says."""
    free = 0 if outcome == "AVAILABLE" else None
    checks = [{"check": "assessed", "outcome": "UNKNOWN", "reason_codes": [c.value]} for c in codes]
    return {
        "option_id": kind,
        "kind": kind,
        "outcome": outcome,
        "checks": checks,
        "total_microusd": free,
        "cash_microusd": free,
        "cost_per_additional_task_microusd": None,
        "cost_per_additional_task_high_microusd": None,
        "counterevidence": [],
        "rollback_owner_ref": None,
    }


def _next_step(analysis: Mapping[str, Any]) -> str:
    if not analysis["cases"]:
        return "collect_evidence"
    if not analysis["clusters"]:
        return "none"
    largest = max(analysis["clusters"], key=lambda item: item["failures"])
    if largest["stage"] == UNATTRIBUTED:
        return "attribute_failures"
    return str(largest["repairs"][0]) if largest["repeated"] else "collect_evidence"


def write_memo(analysis: Any, plan: Any, as_of: str, verdict: Any | None = None) -> dict[str, Any]:
    """The memo for one analysis and one plan. It always needs an owner decision."""
    check_seal("analysis", analysis)
    load_document(plan, "plan")
    if plan["analysis_digest"] != analysis["analysis_digest"]:
        raise OcError(R.GAP_PLAN_STALE, "the plan was written for another analysis")
    if parse_time(plan["written_on"]) > parse_time(as_of):
        raise OcError(R.GAP_DOCUMENT_INVALID, "the plan is from the future")
    if parse_time(plan["expires"]) <= parse_time(as_of):
        raise OcError(R.GAP_EXPIRED, "the plan has expired")
    names = [item["option_id"] for item in plan["options"]]
    if len({*names, "keep_local", "stop", "private_storage"}) != len(names) + 3:
        raise OcError(R.GAP_DOCUMENT_INVALID, "an option ID is repeated or reserved")
    if verdict is not None:
        check_qualification("verdict", verdict)
    evaluated = verdict is not None and verdict["outcome"] in (
        "BELOW_CRITERIA", "PROPOSE_SUPERVISED_USE",
    )  # fmt: skip
    options = [_assess(item, analysis, plan, evaluated) for item in plan["options"]]
    repairs = [item for item in options if item.data["kind"] != "private_storage"]
    ready = [item for item in repairs if item.outcome() == "AVAILABLE"]
    best = min(ready, key=lambda o: (o.per_task_high or 0, o.data["option_id"]), default=None)
    if best is not None:
        recommendation, reasons = "PROPOSE_OPTION", []
    elif not analysis["cases"]:
        recommendation, reasons = "KEEP_LOCAL", [R.GAP_NO_EVIDENCE.value]
    elif repairs and all(o.failed(R.GAP_NO_GAIN, R.GAP_NEGATIVE_CASE) for o in repairs):
        recommendation, reasons = "STOP", [R.GAP_NOTHING_PAYS.value]
    else:
        recommendation, reasons = "KEEP_LOCAL", [R.GAP_NO_OPTION_READY.value]
    rows = [_standing("keep_local"), _standing("stop")]
    if len(repairs) == len(options):
        rows.append(_standing("private_storage", "PENDING", R.GAP_NOT_ASSESSED))
    return seal(
        "memo",
        {
            "schema_version": SCHEMA_VERSION,
            "analysis_digest": analysis["analysis_digest"],
            "plan_digest": digest_object("gap_plan", plan),
            "verdict_digest": verdict["verdict_digest"] if verdict else None,
            "as_of": as_of,
            "expires": plan["expires"],
            "basis": analysis["basis"],
            "recommendation": recommendation,
            "proposed_option_id": best.data["option_id"] if best else None,
            "reason_codes": reasons,
            "next_step": _next_step(analysis),
            "options": rows + [item.row() for item in options],
            "decision": "PENDING_OWNER_DECISION",
            "approved_scope": None,
        },
    )


def approved_option(memo: Any, reviews: ReviewRegistry, as_of: str) -> str | None:
    """The option that the owner approved for exactly this memo, or None."""
    check_seal("memo", memo)
    now = parse_time(as_of)
    if memo["proposed_option_id"] is None or parse_time(memo["expires"]) <= now:
        return None
    for item in reviews.decisions(memo["memo_digest"], as_of):
        if (
            item.decision_type == SCOPE
            and item.role == "release_owner"
            and item.subject_digest == memo["memo_digest"]
            and parse_time(item.decided_at) <= now
            and (item.expires is None or parse_time(item.expires) > now)
        ):
            return str(memo["proposed_option_id"])
    return None
