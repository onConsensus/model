"""Read-only assessment of the local control files."""

from __future__ import annotations

from typing import Any

from oc.core.canonical import DIGEST_PATTERN, digest_object
from oc.core.contracts import SCHEMA_VERSION
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.operations.control import Store, active_problem, check_limits, needs_recovery
from oc.operations.reasons import OperationsReason as R
from oc.operations.telemetry import EventLog


def health(
    store: Store,
    limits: Any,
    policy_revision: str,
    *,
    index_revision: str | None = None,
    model_revision: str | None = None,
    events: EventLog | None = None,
) -> dict[str, Any]:
    """Assess one persisted snapshot without performing recovery or authorizing service."""
    checked = check_limits(limits)
    limits_digest = digest_object("operations_limits", checked)
    for revision in (policy_revision, index_revision, model_revision):
        if revision is not None and (
            not isinstance(revision, str) or not DIGEST_PATTERN.fullmatch(revision)
        ):
            raise OcError(R.OPERATIONS_EVENT_REFUSED, "invalid expected revision")
    body: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "state_digest": None,
        "active": {"index": None, "model": None},
        "restart_subjects": [],
        "policy_revision": None,
        "open_reservations": None,
        "consecutive_failures": None,
    }
    codes: set[R] = set()
    try:
        loaded, version = store.snapshot()
    except (OcError, OSError):
        loaded, version = None, None
        codes.add(R.OPERATIONS_STATE_INVALID)
    if loaded is None:
        if not codes:
            codes.add(R.OPERATIONS_NO_GENERATION)
    else:
        state, restrictions = loaded
        state_digest = digest_object("operations_control", state)
        if needs_recovery(state, restrictions) or state["pending"]:
            codes.add(R.OPERATIONS_RECOVERY_REQUIRED)
        if state["limits_digest"] != limits_digest:
            codes.add(R.OPERATIONS_STATE_INVALID)
        if state["policy_revision"] != policy_revision:
            codes.add(R.OPERATIONS_GENERATION_STALE)
        if problem := active_problem(state):
            codes.add(problem)
        if state["stops"]:
            codes.add(R.OPERATIONS_STOPPED)
        for kind, revision in (("index", index_revision), ("model", model_revision)):
            if revision is not None and not any(
                item["generation_digest"] == state["active"][kind]
                and item["kind"] == kind
                and item["revision"] == revision
                for item in state["generations"]
            ):
                codes.add(R.OPERATIONS_GENERATION_STALE)
        body.update(
            state_digest=state_digest,
            active=state["active"],
            restart_subjects=sorted(digest_object("operations_stop", s) for s in state["stops"]),
            policy_revision=state["policy_revision"],
            open_reservations=len(state["spend"]["reservations"]),
            consecutive_failures=state["consecutive_failures"],
        )
        if events is not None:
            try:
                accounting = _accounting(state, events, checked.get("max_report_bytes"))
            except (OcError, OSError):
                codes.add(R.OPERATIONS_ACCOUNTING_REVIEW)
            else:
                body["accounting"] = accounting
                if (
                    not accounting["log_complete"]
                    or accounting["ready_to_settle"]
                    or accounting["route_conflicts"]
                    or accounting["unreserved_events"]
                ):
                    codes.add(R.OPERATIONS_ACCOUNTING_REVIEW)
        try:
            if store.version() != version:
                codes.add(R.OPERATIONS_RECOVERY_REQUIRED)
        except (OcError, OSError):
            codes.add(R.OPERATIONS_STATE_INVALID)
    body.update(status="NO_DECISION" if codes else "READY", reason_codes=sorted(codes))
    report = body | {"health_digest": digest_object("operations_health", body)}
    validate(report, "v1/operations/health.schema.json")
    return report


def _key(item: dict[str, Any]) -> tuple[str, int]:
    return item["task_digest"], item["attempt"]


def _accounting(state: dict[str, Any], log: EventLog, budget: int | None) -> dict[str, Any]:
    """Compare two snapshots without settling an attempt or exposing identifiers."""
    entries, complete = log.read(required=True, max_bytes=budget)
    events = {_key(event): event for event in entries}
    reservations = {_key(item): item for item in state["spend"]["reservations"]}
    attempts = {_key(item) for item in state["spend"]["attempts"]}
    pending_with_event = events.keys() & reservations.keys()
    conflicts = sum(
        reservations[key].get("route_binding") not in (
            None, digest_object("operations_attempt_route", events[key]["revisions"])
        ) for key in pending_with_event
    )  # fmt: skip
    return {
        "log_complete": complete,
        "ready_to_settle": len(pending_with_event) - conflicts,
        "route_conflicts": conflicts,
        "open_without_event": len(reservations.keys() - events.keys()),
        "settled_without_retained_event": len(attempts - reservations.keys() - events.keys()),
        "unreserved_events": len(events.keys() - attempts),
    }
