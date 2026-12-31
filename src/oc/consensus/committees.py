"""Replay synthetic certificates under one explicit, bounded handoff rule."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from itertools import combinations
from types import MappingProxyType
from typing import Any

from oc.consensus.intersections import Committee, Threshold, bounded_intersection, observed_overlap
from oc.core.canonical import digest_object
from oc.core.contracts import check_version
from oc.core.errors import OcError, Reason
from oc.core.schema import validate

MODEL = "fixture:joint-committee-v1"


@dataclass(frozen=True, slots=True)
class Certificate:
    event_id: str
    epoch: int
    committee: Committee
    purpose: str
    subject: str
    signers: frozenset[str]
    slot: int | None
    state: str

    def approves(
        self,
        epoch: int,
        committee: Committee,
        purpose: str,
        subject: str,
    ) -> bool:
        return (
            self.state == "QUORUM_OBSERVED"
            and self.epoch == epoch
            and self.committee == committee
            and self.purpose == purpose
            and self.subject == subject
        )


def handoff_subject(
    trace_id: str,
    epoch: int,
    old: Committee,
    new: Committee,
) -> str:
    """Bind both approvals to the same transition, weights, bounds and run."""
    return digest_object(
        "consensus.handoff",
        {
            "trace_id": trace_id,
            "model": MODEL,
            "old_epoch": epoch,
            "new_epoch": epoch + 1,
            "old": old.to_dict(),
            "new": new.to_dict(),
        },
    )


def _certificate(
    event: Mapping[str, Any],
    committee: Committee,
    active_epoch: int,
    active: Committee,
) -> Certificate:
    signers = frozenset(event["signers"])
    purpose, slot = event["purpose"], event.get("slot")
    if (purpose == "DECISION") != ("slot" in event):
        raise OcError(Reason.SCHEMA_INVALID, "only decision certificates name a slot")
    state = "QUORUM_OBSERVED"
    if len(signers) != len(event["signers"]) or not signers <= committee.weights.keys():
        state = "INVALID_SIGNERS"
    elif not committee.has_quorum(signers):
        state = "QUORUM_NOT_OBSERVED"
    elif purpose == "HANDOFF_NEW":
        if event["epoch"] != active_epoch + 1:
            state = "EPOCH_OR_COMMITTEE_MISMATCH"
    elif event["epoch"] != active_epoch or committee != active:
        state = "EPOCH_OR_COMMITTEE_MISMATCH"
    return Certificate(
        event["event_id"],
        event["epoch"],
        committee,
        purpose,
        event["subject_digest"],
        signers,
        slot,
        state,
    )


def _transition(
    trace_id: str,
    epoch: int,
    current: Committee,
    proposed: Committee,
    event: Mapping[str, Any],
    certificates: Mapping[str, Certificate],
) -> tuple[str, dict[str, Any]]:
    if event["epoch"] != epoch + 1:
        return "EPOCH_OR_COMMITTEE_MISMATCH", {}
    prior, latter = (certificates.get(event[k]) for k in ("old_certificate", "new_certificate"))
    if prior is None or latter is None:
        return "MISSING_CERTIFICATES", {}
    digest = handoff_subject(trace_id, epoch, current, proposed)
    if not prior.approves(epoch, current, "HANDOFF_OLD", digest) or not latter.approves(
        epoch + 1,
        proposed,
        "HANDOFF_NEW",
        digest,
    ):
        return "CERTIFICATE_SCOPE_MISMATCH", {}
    facts = {
        "old_epoch": epoch,
        "old_committee": current.committee_id,
        "subject_digest": digest,
        "old_certificate": prior.event_id,
        "new_certificate": latter.event_id,
        "observed_overlap": observed_overlap(current, proposed, prior.signers, latter.signers),
        "enumeration": bounded_intersection(current, proposed),
    }
    # Agreement of the two named quorums is the fixture rule; the overlap
    # diagnostic separately describes a direct change without that rule.
    if not (current.supported and proposed.supported):
        return "UNSUPPORTED_FAULT_ENVELOPE", facts
    return "HANDOFF_OBSERVED", facts


def _conflicts(decisions: Mapping[int, dict[tuple[int, str], Certificate]]) -> list[dict[str, Any]]:
    conflicts = []
    for slot, alternatives in sorted(decisions.items()):
        for left, right in combinations(alternatives.values(), 2):
            if left.subject == right.subject:
                continue
            conflicts.append(
                {
                    "slot": slot,
                    "left": left.event_id,
                    "right": right.event_id,
                    "same_epoch": left.epoch == right.epoch,
                    "overlap": observed_overlap(
                        left.committee, right.committee, left.signers, right.signers
                    ),
                }
            )
    return conflicts


def audit(document: Any) -> dict[str, Any]:
    """Check declared signer sets and the exact joint handoff. No signatures are verified."""
    check_version(document)
    validate(document, "v1/consensus/committee_trace.schema.json")
    committees = {
        row["committee_id"]: Committee(
            row["committee_id"],
            MappingProxyType(row["weights"]),
            Threshold(row["threshold"]),
            row["max_faulty_weight"],
        )
        for row in document["committees"]
    }
    for candidate in committees.values():
        if not 1 <= len(candidate.weights) <= 64 or any(
            re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,127}", member) is None
            for member in candidate.weights
        ):
            raise OcError(Reason.SCHEMA_INVALID, "invalid committee membership")
    events = document["events"]
    if len(committees) != len(document["committees"]) or (
        len({event["event_id"] for event in events}) != len(events)
    ):
        raise OcError(Reason.DUPLICATE_ID, "committees and events need unique identifiers")
    trace_id = document["trace_id"]
    initial = document["initial"]
    epoch, current = initial["epoch"], committees.get(initial["committee_id"])
    if current is None:
        raise OcError(Reason.UNKNOWN_SOURCE, "unknown initial committee")
    certificates: dict[str, Certificate] = {}
    decisions: dict[int, dict[tuple[int, str], Certificate]] = {}
    known_handoffs: dict[int, str] = {}
    timeline = []
    incomplete = document["recording"] != "COMPLETE"
    unresolved = incomplete or not current.supported
    previous_tick = 0
    for position, event in enumerate(events):
        tick = event["tick"]
        if tick < previous_tick:
            raise OcError(Reason.SCHEMA_INVALID, "committee trace events are not in time order")
        previous_tick = tick
        kind = event["kind"]
        validate(event, f"v1/consensus/committee_{kind}.schema.json")
        row = {
            "event": event["event_id"],
            "tick": tick,
            "kind": kind,
            "digest": digest_object("consensus.committee_event", event),
            "source_pointer": f"/events/{position}",
        }
        if kind == "gap":
            incomplete = unresolved = True
            timeline.append(row | {"state": "RECORDING_GAP"})
            continue
        committee = committees.get(event["committee_id"])
        if committee is None:
            raise OcError(Reason.UNKNOWN_SOURCE, "event names an unknown committee")
        row |= {"epoch": event["epoch"], "committee_id": committee.committee_id}
        if kind == "certificate":
            cert = _certificate(event, committee, epoch, current)
            certificates[cert.event_id] = cert
            if cert.state == "QUORUM_OBSERVED" and cert.slot is not None:
                decisions.setdefault(cert.slot, {}).setdefault((cert.epoch, cert.subject), cert)
            unresolved |= cert.state != "QUORUM_OBSERVED" or not committee.supported
            timeline.append(
                row
                | {
                    "state": cert.state,
                    "subject_digest": cert.subject,
                    "observed_weight": committee.weigh(cert.signers),
                    "total_weight": committee.total,
                    "fault_envelope_supported": committee.supported,
                }
            )
            continue
        active_id = known_handoffs.get(event["epoch"])
        if active_id is not None:
            state = (
                "CONFLICTING_HANDOFF_REPORT"
                if active_id != committee.committee_id
                else "REPEATED_HANDOFF"
            )
            facts: dict[str, Any] = {}
        else:
            state, facts = _transition(trace_id, epoch, current, committee, event, certificates)
        if state == "HANDOFF_OBSERVED":
            epoch, current = event["epoch"], committee
            known_handoffs[epoch] = current.committee_id
        elif state != "REPEATED_HANDOFF":
            unresolved = True
        timeline.append(row | facts | {"state": state})
    conflicts = _conflicts(decisions)
    return {
        "schema_version": "1.0",
        "trace_id": trace_id,
        "trace_digest": digest_object("consensus.committee_trace", document),
        "model_revision": MODEL,
        "state": (
            "CONFLICT_OBSERVED"
            if conflicts or any(row["state"] == "CONFLICTING_HANDOFF_REPORT" for row in timeline)
            else "UNRESOLVED"
            if unresolved
            else "OBSERVATIONS_CHECKED"
        ),
        "recording_complete": not incomplete,
        "last_active_epoch": epoch,
        "last_active_committee": current.committee_id,
        "timeline": timeline,
        "conflicting_decisions": conflicts,
        "finality": "NOT_ESTABLISHED",
        "scope": "Synthetic joint handoff, persistent faults, and declared signer sets only.",
    }
