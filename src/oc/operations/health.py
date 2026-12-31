"""Read-only assessment of the local control files."""

from __future__ import annotations

from typing import Any

from oc.core.canonical import DIGEST_PATTERN, digest_object
from oc.core.contracts import SCHEMA_VERSION
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.operations.control import Store, active_problem, check_limits, needs_recovery
from oc.operations.reasons import OperationsReason as R


def health(
    store: Store,
    limits: Any,
    policy_revision: str,
    *,
    index_revision: str | None = None,
) -> dict[str, Any]:
    """Assess one persisted snapshot without performing recovery or authorizing service."""
    limits_digest = digest_object("operations_limits", check_limits(limits))
    for revision in (policy_revision, index_revision):
        if revision is not None and not DIGEST_PATTERN.fullmatch(revision):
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
        loaded = store.load()
    except (OcError, OSError):
        loaded = None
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
        if index_revision is not None and not codes:
            active_index = state["active"]["index"]
            if not any(
                item["generation_digest"] == active_index and item["revision"] == index_revision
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
    body.update(status="NO_DECISION" if codes else "READY", reason_codes=sorted(codes))
    report = body | {"health_digest": digest_object("operations_health", body)}
    validate(report, "v1/operations/health.schema.json")
    return report
