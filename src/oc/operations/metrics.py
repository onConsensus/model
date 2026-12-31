"""Rates and costs from events. Failed attempts are always in the totals."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import SCHEMA_VERSION
from oc.core.schema import validate
from oc.evaluation.stats import percentile, rate
from oc.evaluation.taxonomy import FAMILIES
from oc.operations.control import check_limits
from oc.operations.reasons import OperationsReason as R
from oc.operations.telemetry import EventLog, event_digest, merge

Event = Mapping[str, Any]


def _sum(values: Sequence[int | None]) -> dict[str, int | None]:
    missing = sum(value is None for value in values)
    total = None if missing else sum(value for value in values if value is not None)
    return {"total": total, "missing": missing}


def _cost_per(total: int | None, units: int) -> dict[str, Any]:
    code = None
    if total is None:
        code = R.OPERATIONS_COST_UNKNOWN.value
    elif units == 0:
        code = R.OPERATIONS_NO_UNITS.value
    return {
        "total_microusd": total,
        "units": units,
        "per_unit_microusd": -(-total // units) if total is not None and units else None,
        "reason_code": code,
    }


def _block(events: Sequence[Event]) -> dict[str, Any]:
    final = {event["task_digest"]: event for event in events}  # sorted, so the last attempt wins
    last = list(final.values())
    outcomes: dict[str, int] = {}
    for event in last:
        outcomes[event["outcome"]] = outcomes.get(event["outcome"], 0) + 1
    checked = [event["quality"] for event in events if event["quality"]]
    reviewed = [e["review"]["corrected"] for e in events if e["review"]["corrected"] is not None]
    reproductions = [e["reproduction"]["result"] for e in events if e["reproduction"]]
    run = [result for result in reproductions if result != "NOT_RUN"]
    # Every change counts. A later attempt does not undo an earlier defect.
    changes = [event["change"] for event in events if event["change"]]
    decided = [c["decision"] for c in changes if c["decision"] != "PENDING"]
    builds = [c["build"] for c in changes if c["build"] != "NOT_RUN"]
    regressions = [c["regression"] for c in changes if c["regression"] != "NOT_CHECKED"]
    accepted = [c["escaped_critical"] for c in changes if c["decision"] == "ACCEPTED"]
    looked = [value for value in accepted if value is not None]

    def share(name: str, of: str) -> dict[str, int | None]:
        return rate(sum(q[name] for q in checked), sum(q[of] for q in checked))

    cost = _sum([event["cost_microusd"] for event in events])["total"]
    change_tasks = {event["task_digest"] for event in events if event["change"]}
    change_cost = _sum([e["cost_microusd"] for e in events if e["task_digest"] in change_tasks])
    durations = [e["duration_ms"] for e in events if e["duration_ms"] is not None]
    memory = [e["resources"]["peak_memory_bytes"] for e in events]
    incidents: dict[str, int] = {}
    for event in events:
        if event["incident_class"]:
            incidents[event["incident_class"]] = incidents.get(event["incident_class"], 0) + 1
    return {
        "tasks": len(final),
        "attempts": len(events),
        "retries": len(events) - len(final),
        "outcomes": outcomes,
        "attempt_outcomes": dict(Counter(event["outcome"] for event in events)),
        "failed_attempts": sum(event["outcome"] == "FAILED" for event in events),
        "rates": {
            "verified": rate(outcomes.get("VERIFIED", 0), len(final)),
            "unsupported_assertion": share("unsupported_assertions", "assertions"),
            "incorrect_citation": share("incorrect_citations", "citations"),
            "false_assurance": rate(sum(q["false_assurances"] > 0 for q in checked), len(checked)),
            "reproduction_matched": rate(run.count("MATCHED"), len(run)),
            "reviewer_correction": rate(sum(reviewed), len(reviewed)),
            "change_accepted": rate(decided.count("ACCEPTED"), len(decided)),
            "build_passed": rate(builds.count("PASS"), len(builds)),
            "regression_found": rate(regressions.count("FOUND"), len(regressions)),
            "critical_defect_escaped": rate(sum(looked), len(looked)),
        },
        "not_checked": {
            "quality": len(events) - len(checked),
            "review": len(events) - len(reviewed),
            "reproduction": len(reproductions) - len(run),
            "change_decision": len(changes) - len(decided),
            "build": len(changes) - len(builds),
            "regression": len(changes) - len(regressions),
            "escaped_defect": len(accepted) - len(looked),
        },
        "cost_per_verified_task": _cost_per(cost, outcomes.get("VERIFIED", 0)),
        "cost_per_accepted_change": _cost_per(change_cost["total"], decided.count("ACCEPTED")),
        "duration_ms": {
            "p50": percentile(durations, 50),
            "p95": percentile(durations, 95),
            "missing": len(events) - len(durations),
        },
        "calls": sum(event["calls"] for event in events),
        "tokens": _sum([event["tokens"] for event in events]),
        "max_memory_bytes": max((value for value in memory if value is not None), default=None),
        "memory_measurements_missing": sum(value is None for value in memory),
        "energy_millijoules": _sum([e["resources"]["energy_millijoules"] for e in events]),
        "reviewer_minutes": _sum([event["review"]["minutes"] for event in events]),
        "incidents": incidents,
    }


def summarize(events: Sequence[Any], limits: Any, *, log_complete: bool = True) -> dict[str, Any]:
    """One summary for a set of events. The same events give the same bytes."""
    checked = check_limits(limits)
    return _summarize(merge(events), checked, log_complete)


def summarize_log(log: EventLog, limits: Any) -> dict[str, Any]:
    """Summarize already validated, deduplicated local events."""
    checked = check_limits(limits)
    events, complete = log.read(required=True, max_bytes=checked.get("max_report_bytes"))
    return _summarize(events, checked, complete)


def _summarize(held: Sequence[Event], limits: Any, log_complete: bool) -> dict[str, Any]:
    highest: dict[str, int] = {}
    for event in held:
        highest[event["task_digest"]] = max(highest.get(event["task_digest"], 0), event["attempt"])
    missing = sum(highest.values()) - len(held)
    days = sorted(event["recorded_on"] for event in held)
    revisions = {
        name: sorted({e["revisions"][name] for e in held if e["revisions"][name] is not None})
        for name in ("model", "index", "policy")
    }
    families: dict[str, list[Event]] = {name: [] for name in FAMILIES}
    for event in held:
        families[event["family"]].append(event)
    body: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "events_digest": digest_object("operations_events", [event_digest(e) for e in held]),
        "first_day": days[0] if days else None,
        "last_day": days[-1] if days else None,
        "complete": log_complete and missing == 0,
        "missing_attempts": missing,
        "retention": {
            "days": limits["retention_days"],
            "review_digest": limits["retention_review_digest"],
        },
        "revisions": revisions,
        "overall": _block(held),
        "families": {name: _block(events) for name, events in families.items()},
    }
    if not body["complete"]:
        # A lost attempt had a cost, so no total can be trusted.
        for block in (body["overall"], *body["families"].values()):
            for name in ("cost_per_verified_task", "cost_per_accepted_change"):
                block[name] |= {
                    "total_microusd": None,
                    "per_unit_microusd": None,
                    "reason_code": R.OPERATIONS_LOG_INCOMPLETE.value,
                }
    if "max_p95_duration_ms" in limits:
        observed = body["overall"]["duration_ms"]
        threshold = limits["max_p95_duration_ms"]
        status = "UNKNOWN"
        if body["complete"] and observed["missing"] == 0 and observed["p95"] is not None:
            status = "DEGRADED" if observed["p95"] > threshold else "WITHIN_LIMIT"
        body["latency_check"] = {
            "status": status, "limit_ms": threshold, "observed_p95_ms": observed["p95"],
            "measured_attempts": len(held) - observed["missing"], "attempts": len(held),
        }  # fmt: skip
    summary = body | {"summary_digest": digest_object("operations_summary", body)}
    validate(summary, "v1/operations/summary.schema.json")
    return summary
