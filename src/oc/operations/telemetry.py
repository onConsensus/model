"""Redacted events: one for each attempt at a task.

Redaction works by construction. An event has no free-text member: every string
is a digest, a time or one of a fixed set, and an unknown member is refused.
"""

from __future__ import annotations

import datetime as dt
import os
import stat
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from oc.core.canonical import MAX_DOCUMENT_BYTES, canonical_bytes, digest_object, loads
from oc.core.contracts import SCHEMA_VERSION, Receipt, Status, Task, check_version, parse_time
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.operations.reasons import OperationsReason as R

EVENT = "v1/operations/event.schema.json"
CUT_OFF = "cut_off_by"  # an event was lost, on this day at the latest
_OUTCOME = {
    Status.ANSWERED: "UNVERIFIED",  # only a person's review record makes it VERIFIED
    Status.NO_DECISION: "ABSTAINED",
    Status.DENIED: "BLOCKED",
    Status.FAILED: "FAILED",
    Status.CANCELLED: "CANCELLED",
}


def day(time: str) -> str:
    return parse_time(time).strftime("%Y-%m-%dT00:00:00Z")


def check_event(event: Any) -> dict[str, Any]:
    """The event as stored, or OPERATIONS_EVENT_REFUSED.

    The refusal never says which value was wrong: it may be a secret that ended
    up in the wrong member.
    """
    try:
        check_version(event)
        validate(event, EVENT)
        valid = event["recorded_on"] == day(event["recorded_on"])
        stored: dict[str, Any] = loads(canonical_bytes(event))
    except OcError:
        valid = False
    if valid:
        change, reproduction, quality = event["change"], event["reproduction"], event["quality"]
        reviewed = event["outcome"] in ("VERIFIED", "REJECTED")
        valid = reviewed == (event["verification_digest"] is not None)
        if change:
            decided = change["decision"] != "PENDING"
            valid &= decided == (change["decision_digest"] is not None)
            valid &= change["escaped_critical"] is None or change["decision"] == "ACCEPTED"
        if reproduction and reproduction["authorization_digest"] is None:
            valid &= reproduction["result"] == "NOT_RUN"  # nobody authorized a run
        if quality:
            valid &= quality["unsupported_assertions"] <= quality["assertions"]
            valid &= quality["incorrect_citations"] <= quality["citations"]
        # Exact tools call no model, so a model revision would be a mistake.
        valid &= (event["route_kind"] == "MODEL") == (event["revisions"]["model"] is not None)
    if not valid:
        raise OcError(R.OPERATIONS_EVENT_REFUSED, "not a valid redacted event")
    return stored


def event_digest(event: Mapping[str, Any]) -> str:
    return digest_object("operations_event", dict(event))


def event_for(
    task: Task,
    *,
    attempt: int,
    recorded_at: str,
    family: str,
    receipt: Receipt | None,
    route: Mapping[str, Any],
    index: str | None = None,
    hosted: bool = False,
    duration_ms: int | None = None,
    calls: int = 0,
    cost_microusd: int | None = None,
    tokens: int | None = None,
    peak_memory_bytes: int | None = None,
    energy_millijoules: int | None = None,
) -> dict[str, Any]:
    """Build an event from a task, its route document and its receipt.

    Only digests, enums and counts are taken over. `receipt` is None if the
    attempt crashed: that attempt still becomes an event, with outcome FAILED.
    """
    if receipt is not None and receipt.task_digest != task.digest:
        raise OcError(R.OPERATIONS_EVENT_REFUSED, "the receipt is for another task")
    if "kind" not in route or "card_digest" not in route:
        raise OcError(R.OPERATIONS_EVENT_REFUSED, "a full route document is required")
    if (
        route.get("task_digest", task.digest) != task.digest
        or route.get("policy_revision", task.policy_revision) != task.policy_revision
    ):
        raise OcError(R.OPERATIONS_EVENT_REFUSED, "the route does not match the task and policy")
    usage = receipt.usage if receipt else None
    return check_event(
        {
            "schema_version": SCHEMA_VERSION,
            "task_digest": task.digest,
            "attempt": attempt,
            "recorded_on": day(recorded_at),
            "family": family,
            "route_kind": route["kind"],
            "destination": "hosted" if hosted else "local",
            "revisions": {
                "model": route["card_digest"],
                "index": index,
                "policy": task.policy_revision,
                "sources": digest_object(
                    "operations_sources", sorted({s.digest for s in task.source_refs})
                ),
            },
            "duration_ms": duration_ms,
            "calls": calls,
            "tokens": usage.tokens if usage else tokens,
            "cost_microusd": usage.cost_microusd if usage else cost_microusd,
            "resources": {
                "peak_memory_bytes": peak_memory_bytes,
                "energy_millijoules": energy_millijoules,
            },
            "outcome": _OUTCOME[receipt.status] if receipt else "FAILED",
            "verification_digest": None,
            "review": {"minutes": None, "corrected": None},
            "quality": None,
            "reproduction": None,
            "change": None,
            "incident_class": None,
        }
    )


# What people add after the attempt. Everything the machine measured is final.
_LATER = (
    "outcome", "verification_digest", "review", "quality", "reproduction", "change",
    "incident_class",
)  # fmt: skip
_OPEN = (None, "UNVERIFIED", "PENDING", "NOT_RUN", "NOT_CHECKED")


def _fills(old: Any, new: Any) -> bool:
    if isinstance(old, dict) and isinstance(new, dict):
        return all(_fills(old[name], new[name]) for name in old)
    return bool(old == new) or (not isinstance(old, dict) and old in _OPEN)


def _amends(old: Mapping[str, Any], new: Mapping[str, Any]) -> bool:
    """Whether `new` only adds a review result to `old`."""
    return all(
        _fills(old[name], new[name]) if name in _LATER else old[name] == new[name] for name in old
    )


def merge(events: Iterable[Any]) -> list[dict[str, Any]]:
    """Valid events in a fixed order, each attempt once.

    An identical repeat is dropped, so a retried delivery is not charged twice.
    A later event may add what a reviewer found. Any other difference between
    two events for one attempt is an error, not a choice.
    """
    return _merge_valid(check_event(item) for item in events)


def _merge_valid(events: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    held: dict[tuple[str, int], dict[str, Any]] = {}
    families: dict[str, str] = {}
    for event in events:
        task = event["task_digest"]
        if families.setdefault(task, event["family"]) != event["family"]:
            raise OcError(R.OPERATIONS_ATTEMPT_CONFLICT, "one task has two task families")
        key = (task, event["attempt"])
        old = held.setdefault(key, event)
        if _amends(old, event):
            held[key] = event
        elif not _amends(event, old):
            raise OcError(R.OPERATIONS_ATTEMPT_CONFLICT, "one attempt has two different events")
    return [held[key] for key in sorted(held)]


def retained(events: Sequence[Mapping[str, Any]], days: int, as_of: str) -> list[Mapping[str, Any]]:
    """Events that are still inside the retention period."""
    oldest = _retention_start(days, as_of)
    return [event for event in events if parse_time(event["recorded_on"]) >= oldest]


def _retention_start(days: int, as_of: str) -> dt.datetime:
    if type(days) is not int or not 1 <= days <= 3650:
        raise OcError(R.OPERATIONS_EVENT_REFUSED, "invalid retention period")
    try:
        return parse_time(day(as_of)) - dt.timedelta(days=days)
    except OverflowError:
        raise OcError(R.OPERATIONS_EVENT_REFUSED, "invalid retention date") from None


class EventLog:
    """An `EventSink` that appends to a file on this machine, one event per line."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def record(self, event: Mapping[str, Any]) -> None:
        event = check_event(event)
        held, marks, cut_off = self._lines()
        merged = _merge_valid([*held, event])
        if cut_off:
            # Never append to half a line. Note the loss before going on.
            latest = max(item["recorded_on"] for item in merged)
            self._rewrite([*merged, *marks, {CUT_OFF: latest}])
            return
        if event in held:
            return
        handle = os.open(self._path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(handle, "ab") as stream:
            stream.write(canonical_bytes(dict(event)) + b"\n")
            stream.flush()
            os.fsync(stream.fileno())

    def _lines(self) -> tuple[list[dict[str, Any]], list[dict[str, str]], bool]:
        """Events, marks of earlier losses, and whether the last line is cut off."""
        events: list[dict[str, Any]] = []
        marks: list[dict[str, str]] = []
        try:
            handle = os.open(self._path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return events, marks, False
        try:
            with os.fdopen(handle, "rb") as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    raise OcError(R.OPERATIONS_EVENT_REFUSED, "log must be a regular file")
                while line := stream.readline(MAX_DOCUMENT_BYTES + 2):
                    if len(line) > MAX_DOCUMENT_BYTES + 1:
                        raise OcError(R.OPERATIONS_EVENT_REFUSED, "oversized log entry")
                    if not line.endswith(b"\n"):
                        return events, marks, True
                    item = loads(line[:-1])
                    if isinstance(item, dict) and item.keys() == {CUT_OFF}:
                        value = item[CUT_OFF]
                        if not isinstance(value, str) or day(value) != value:
                            raise OcError(R.OPERATIONS_EVENT_REFUSED, "invalid loss marker")
                        marks.append({CUT_OFF: value})
                    else:
                        events.append(check_event(item))
        except OcError:
            raise OcError(R.OPERATIONS_EVENT_REFUSED, "invalid operations log entry") from None
        return events, marks, False

    def _rewrite(self, items: Iterable[Any]) -> None:
        handle, temporary = tempfile.mkstemp(prefix=".operations-log.", dir=self._path.parent)
        fresh = Path(temporary)
        try:
            with os.fdopen(handle, "wb") as stream:
                for item in items:
                    stream.write(canonical_bytes(item) + b"\n")
                stream.flush()
                os.fsync(stream.fileno())
            fresh.replace(self._path)
            directory = os.open(self._path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            fresh.unlink(missing_ok=True)

    def read(self) -> tuple[list[dict[str, Any]], bool]:
        """The events, and whether none was lost.

        A crash can cut off the last line. That line is left out and reported,
        also after more events were recorded. Damage anywhere else is an error.
        """
        events, marks, cut_off = self._lines()
        return _merge_valid(events), not cut_off and not marks

    def expire(self, days: int, as_of: str) -> int:
        """Delete events older than `days`. Returns how many were removed.

        The mark of a lost event stays as long as that event could have.
        """
        oldest = _retention_start(days, as_of)
        held, marks, cut_off = self._lines()
        if cut_off:
            marks.append({CUT_OFF: day(as_of)})
        events = _merge_valid(held)
        kept = [item for item in events if parse_time(item["recorded_on"]) >= oldest]
        self._rewrite([*kept, *(mark for mark in marks if parse_time(mark[CUT_OFF]) >= oldest)])
        return len(events) - len(kept)
