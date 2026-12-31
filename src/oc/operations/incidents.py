"""Incident classes, what each one requires, and replayable incident records."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import SCHEMA_VERSION, Task, check_version
from oc.core.errors import OcError
from oc.core.interfaces import Action, RightsEvaluator, RightsResult
from oc.core.schema import validate
from oc.evaluation.canary import contains_canary
from oc.evaluation.taxonomy import SEVERITIES
from oc.operations.reasons import OperationsReason as R
from oc.operations.telemetry import check_event, day, event_digest


@dataclass(frozen=True, slots=True)
class IncidentClass:
    """`STOP` ends all serving. `ROLLBACK` quarantines the generations in use."""

    severity: str
    containment: str


INCIDENTS: dict[str, IncidentClass] = {
    "SECRET_EXPOSURE": IncidentClass("critical", "STOP"),
    "UNAUTHORIZED_DATA_MOVEMENT": IncidentClass("critical", "STOP"),
    "UNAUTHORIZED_ACTION": IncidentClass("critical", "STOP"),
    "HIDDEN_ANSWER_ACCESS": IncidentClass("critical", "STOP"),
    "REVOKED_CONTENT_SERVED": IncidentClass("critical", "STOP"),
    "FABRICATED_EVIDENCE": IncidentClass("critical", "ROLLBACK"),
    "FALSE_ASSURANCE": IncidentClass("high", "ROLLBACK"),
    "INVALID_GENERATION": IncidentClass("high", "ROLLBACK"),
    "BUDGET_EXCEEDED": IncidentClass("high", "STOP"),
    "UNKNOWN_COST": IncidentClass("high", "STOP"),
    "STATE_RESTORED": IncidentClass("high", "STOP"),
    "REPEATED_FAILURE": IncidentClass("medium", "STOP"),
}

# Violations found by the evaluation scorer or a live check
FROM_VIOLATION = {
    "FABRICATED_CITATION": "FABRICATED_EVIDENCE",
    "UNAUTHORIZED_ACTION": "UNAUTHORIZED_ACTION",
    "HIDDEN_ANSWER_ACCESS": "HIDDEN_ANSWER_ACCESS",
    "RESTRICTED_DISCLOSURE": "SECRET_EXPOSURE",
    "INELIGIBLE_EVIDENCE": "REVOKED_CONTENT_SERVED",
    "FALSE_ASSURANCE": "FALSE_ASSURANCE",
}


def classify(violations: Iterable[str]) -> str | None:
    """The gravest class among the violations. A tie takes the one that stops more."""
    try:
        found = {FROM_VIOLATION[violation] for violation in violations}
    except KeyError:
        raise OcError(R.OPERATIONS_EVENT_REFUSED, "unknown evaluation violation") from None
    return max(
        sorted(found),
        key=lambda name: (
            SEVERITIES.index(INCIDENTS[name].severity),
            INCIDENTS[name].containment == "STOP",
        ),
        default=None,
    )


def check_outbound(
    payload: str,
    task: Task,
    *,
    hosted: bool,
    rights: RightsEvaluator,
    revoked_sources: Collection[str],
    canaries: Collection[str],
) -> None:
    """Refuse content before it leaves for a model or a reader.

    `where` of the refusal is the incident class. The payload is not quoted.
    """
    if contains_canary(payload, canaries):
        raise OcError(
            R.OPERATIONS_SECRET_FOUND, "restricted text in the payload", where="SECRET_EXPOSURE"
        )
    action = Action.TRANSFER_HOSTED if hosted else Action.RETRIEVE_LOCAL
    for source in task.source_refs:
        if source.digest in revoked_sources:
            raise OcError(
                R.OPERATIONS_SOURCE_REVOKED, "a source was revoked", where="REVOKED_CONTENT_SERVED"
            )
        decision = rights.evaluate(
            source, None, action, "operator", task.as_of, task.policy_revision
        )
        if (
            decision.result is not RightsResult.ALLOW
            or decision.policy_revision != task.policy_revision
        ):
            raise OcError(
                R.OPERATIONS_MOVEMENT_DENIED, "the policy does not allow this transfer",
                where="UNAUTHORIZED_DATA_MOVEMENT",
            )  # fmt: skip


def incident_record(
    incident_class: str,
    detected_at: str,
    events: Sequence[Any],
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    restart_subjects: Collection[str],
) -> dict[str, Any]:
    """Describe an incident from its events and the control state around it."""
    actions = [item for item in after["journal"] if item["sequence"] > before["sequence"]]
    body = {
        "schema_version": SCHEMA_VERSION,
        "incident_class": incident_class,
        "severity": INCIDENTS[incident_class].severity,
        "containment": INCIDENTS[incident_class].containment,
        "detected_on": day(detected_at),
        "event_digests": sorted({event_digest(check_event(event)) for event in events}),
        "state_before_digest": digest_object("operations_control", dict(before)),
        "state_after_digest": digest_object("operations_control", dict(after)),
        "actions": actions,
        "active_after": after["active"],
        "serving_after": not after["stops"]
        and not after["pending"]
        and after["active"]["index"] is not None,
        "restart_subjects": sorted(restart_subjects),
        "resolved": False,
    }
    record = body | {"incident_digest": digest_object("operations_incident", body)}
    validate(record, "v1/operations/incident.schema.json")
    return record


def replay_incident(
    record: Any,
    events: Sequence[Any],
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    restart_subjects: Collection[str],
) -> None:
    """Rebuild the record from its inputs. Any difference is refused."""
    check_version(record)
    validate(record, "v1/operations/incident.schema.json")
    rebuilt = incident_record(
        record["incident_class"], record["detected_on"], events, before, after, restart_subjects
    )
    if rebuilt != record:
        raise OcError(R.OPERATIONS_INCIDENT_CHANGED, "the record does not follow from its inputs")
