"""The recorded events and the graph of what depends on what.

Both only grow. An event never changes or removes a node, so the state at any
earlier time can be worked out again.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import check_version, parse_time
from oc.core.errors import OcError
from oc.core.interfaces import HumanDecision
from oc.core.schema import validate
from oc.corrections.reasons import CorrectionsReason as R

Span = tuple[int, int]

# The decision that confirms each kind of event, in the words of the review area (#6).
CONFIRMED_BY = {
    "clarification": "editorial_acceptance",
    "correction": "editorial_acceptance",
    "supersession": "editorial_acceptance",
    "retraction": "claim_retraction",
    "source_withdrawal": "rights_interpretation",
    "embargo_change": "embargo_lift",
}


@dataclass(frozen=True, slots=True)
class Link:
    """`relies` is False for a mere mention, such as an entry in a reading list."""

    digest: str
    relies: bool
    span: Span | None


@dataclass(frozen=True, slots=True)
class Node:
    """One exact version of something. `name` is shared by its versions."""

    digest: str
    name: str
    kind: str
    owner: str | None
    public: bool
    archived: bool
    embargo_until: str | None
    depends_on: tuple[Link, ...]


@dataclass(frozen=True, slots=True)
class Event:
    event_id: str
    kind: str
    target: str
    affected: tuple[Span, ...]
    effective_at: str
    recorded_at: str
    successor: str | None
    embargo_until: str | None
    public_note: str | None
    receipt: str | None
    digest: str


def _span(data: Mapping[str, int] | None) -> Span | None:
    return (data["start_line"], data["end_line"]) if data else None


def event_digest(body: Mapping[str, Any]) -> str:
    """What a receipt has to name. The receipt itself is not part of it."""
    return digest_object("corrections.event", {k: v for k, v in body.items() if k != "receipt"})


def _event(body: Mapping[str, Any]) -> Event:
    embargo = body["kind"] == "embargo_change"
    if body["embargo_until"] and not embargo or body["successor"] and embargo:
        raise OcError(R.CORRECTIONS_FIELD_MISPLACED, "the field does not fit this kind of event")
    parse_time(body["effective_at"]), parse_time(body["recorded_at"])
    if body["embargo_until"]:
        parse_time(body["embargo_until"])
    return Event(
        body["event_id"], body["kind"], body["target"],
        tuple(s for item in body["affected"] or () if (s := _span(item))),
        body["effective_at"], body["recorded_at"], body["successor"], body["embargo_until"],
        body["public_note"], body["receipt"], event_digest(body),
    )  # fmt: skip


class Record:
    """A `v1/corrections/record` document."""

    def __init__(self, document: Any) -> None:
        check_version(document)
        validate(document, "v1/corrections/record.schema.json")
        self.nodes: dict[str, Node] = {}
        for item in sorted(document["nodes"], key=lambda n: str(n["digest"])):
            if item["digest"] in self.nodes:
                raise OcError(R.CORRECTIONS_NODE_REPEATED, "two nodes have one digest")
            links = tuple(Link(d["digest"], d["relation"] == "relies_on", _span(d["span"]))
                          for d in item["depends_on"])  # fmt: skip
            self.nodes[item["digest"]] = Node(**(item | {"depends_on": links}))
        events: dict[str, Event] = {}
        for body in document["events"]:
            event = _event(body)
            known = events.setdefault(event.event_id, event)
            # The same event may arrive twice, once before and once after its receipt.
            if known.digest != event.digest:
                raise OcError(R.CORRECTIONS_EVENT_CONFLICT, "one event_id has two contents")
            if known.receipt is None:
                events[event.event_id] = event
        self.events = sorted(events.values(), key=lambda e: (parse_time(e.recorded_at), e.event_id))
        self.completions = {c["action_id"]: c for c in document["completions"]}
        self._decisions = [HumanDecision(**d) for d in document["decisions"]]

    def decisions(self, subject_digest: str, as_of: str) -> Sequence[HumanDecision]:
        """Imported receipts, for use until the review registry (#6) is connected."""
        now = parse_time(as_of)
        mine = (d for d in self._decisions if d.subject_digest == subject_digest)
        return tuple(d for d in mine if parse_time(d.decided_at) <= now)

    def node(self, digest: str) -> Node:
        try:
            return self.nodes[digest]
        except KeyError:
            raise OcError(R.CORRECTIONS_NODE_UNKNOWN, "no node has this digest") from None
