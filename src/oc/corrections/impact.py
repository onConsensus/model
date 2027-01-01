"""The private impact report: states before and after, and what people have to do."""

from __future__ import annotations

from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import parse_time
from oc.core.interfaces import ReviewRegistry
from oc.core.schema import validate
from oc.corrections.log import Event, Node, Record
from oc.corrections.reasons import CorrectionsReason as R
from oc.corrections.state import State, Timeline

# What follows for each kind of thing: first stop its use, then repair it.
_REVOKED = frozenset({"claim", "cached_answer", "index_entry", "benchmark", "summary"})
_REPAIR = {
    "source": "find_replacement",
    "claim": "review_claim",
    "citation": "review_text",
    "article": "review_text",
    "summary": "rebuild",
    "reading_list": "review_text",
    "rendered": "rebuild",
    "cached_answer": "answer_again",
    "index_entry": "reindex",
    "benchmark": "review_case",
}
_AFTER_REVOCATION = frozenset({"rebuild", "answer_again", "reindex"})


def _action(kind: str, node: Node | None, digest: str, cause: str) -> dict[str, Any]:
    """The ID depends only on what has to be done, so a replay asks for nothing new."""
    body = {"kind": kind, "digest": digest, "cause": cause}
    return {
        "action_id": digest_object("corrections.action", body)[7:23], **body,
        "name": node.name if node else None, "owner": node.owner if node else None,
    }  # fmt: skip


def _cause(states: dict[str, State], digest: str, known: list[Event]) -> str:
    """The digest of the latest event at the start of the path to this node."""
    start = (states[digest].via or (digest,))[0]
    mine = [e.digest for e in known if e.target == start]
    return mine[-1] if mine else start


def impact(
    record: Record, as_of: str, known_at: str | None = None, *,
    since: str | None = None, reviews: ReviewRegistry | None = None,
) -> dict[str, Any]:  # fmt: skip
    """A `v1/corrections/impact` document for everything recorded after `since`."""
    known_at, line = known_at or as_of, Timeline(record, reviews)
    now = line.states(as_of, known_at)
    events = [e for e in record.events if parse_time(e.recorded_at) <= parse_time(known_at)]
    active = [e for e in events if parse_time(e.effective_at) <= parse_time(as_of)]
    new = [e for e in events if since is None or parse_time(e.recorded_at) > parse_time(since)]
    unknown_targets = {e.target for e in new if e in active and e.target not in record.nodes}
    # What the same time looked like before the events in question were recorded.
    then = Timeline(_without(record, {e.event_id for e in new}), reviews).states(as_of, known_at)
    before_all = (
        then
        if since is None
        else Timeline(_without(record, {e.event_id for e in active}), reviews).states(
            as_of, known_at
        )
    )
    nodes, revoke, repair = [], [], []
    prerequisites = []
    unresolved: list[dict[str, Any]] = []
    for digest, state in sorted(now.items()):
        node = record.nodes.get(digest)
        before = then.get(digest, State("unknown"))
        cause = _cause(now, digest, active)
        if (
            node
            and not node.archived
            and node.kind in _REVOKED
            and not state.usable
            and state != before_all.get(digest, State("unknown"))
        ):
            prerequisites.append(_action("revoke", node, digest, cause))
        if digest in unknown_targets:
            unresolved.append(
                {"code": R.CORRECTIONS_TARGET_UNKNOWN.value, "digest": digest, "owner": None}
            )
        gap = since is None and R.CORRECTIONS_DEPENDENCY_UNKNOWN.value in state.codes
        if state == before and not gap:
            continue
        nodes.append({
            "digest": digest, "name": node.name if node else None,
            "kind": node.kind if node else None, "archived": bool(node and node.archived),
            "distance": max(len(state.via) - 1, 0), "via": list(state.via),
            "original": before.state, "amended": state.state, "codes": list(state.codes),
            "successor": state.successor,
        })  # fmt: skip
        for code in state.codes:
            if code in _OPEN:
                unresolved.append({"code": code, "digest": digest,
                                   "owner": node.owner if node else None})  # fmt: skip
        if node is None or node.archived:
            continue
        if node.owner is None and state.state != "current":
            unresolved.append({"code": R.CORRECTIONS_OWNER_MISSING.value, "digest": digest,
                               "owner": None})  # fmt: skip
        if not state.usable and node.kind in _REVOKED:
            revoke.append(_action("revoke", node, digest, cause))
        # A replaced version has its successor, and an embargo ends without repair.
        if state.state not in ("current", "embargoed", "replaced"):
            repair.append(_action(_REPAIR[node.kind], node, digest, cause))
    earliest = {e.digest: max(e.effective_at, e.recorded_at, key=parse_time) for e in active}
    actions = _order(record, revoke, repair, prerequisites, known_at, earliest)
    report = {
        "schema_version": "1.0", "as_of": as_of, "known_at": known_at,
        "events": [{
            "event_id": e.event_id, "digest": e.digest, "kind": e.kind, "target": e.target,
            "effective_at": e.effective_at, "recorded_at": e.recorded_at,
            "retroactive": parse_time(e.effective_at) < parse_time(e.recorded_at),
            "confirmed": line.confirmed(e, known_at),
        } for e in new],
        "nodes": nodes, "actions": actions, "unresolved": unresolved,
        "pending_owners": sorted({a["owner"] for a in actions
                                  if a["owner"] and a["state"] != "done"}),
    }  # fmt: skip
    validate(report, "v1/corrections/impact.schema.json")
    return report


_OPEN = {
    R.CORRECTIONS_RECEIPT_MISSING, R.CORRECTIONS_SUCCESSOR_MISSING, R.CORRECTIONS_SUCCESSOR_LOOP,
    R.CORRECTIONS_SUCCESSOR_NOT_CURRENT, R.CORRECTIONS_SUCCESSORS_DIFFER,
    R.CORRECTIONS_DEPENDENCY_UNKNOWN,
}  # fmt: skip


def _without(record: Record, event_ids: set[str]) -> Record:
    copy = object.__new__(Record)
    copy.__dict__ = record.__dict__ | {
        "events": [e for e in record.events if e.event_id not in event_ids]
    }
    return copy


def _order(
    record: Record,
    revoke: list[dict[str, Any]],
    repair: list[dict[str, Any]],
    prerequisites: list[dict[str, Any]],
    known_at: str,
    earliest: dict[str, str],
) -> list[dict[str, Any]]:
    """Nothing is built again before every use of the old version has stopped."""

    def completed_at(action: dict[str, Any]) -> str | None:
        done = record.completions.get(action["action_id"])
        cause = earliest.get(action["cause"])
        if done is None or parse_time(done["at"]) > parse_time(known_at):
            return None
        if cause and parse_time(done["at"]) < parse_time(cause):
            return None
        return str(done["at"])

    revocations = [completed_at(a) for a in prerequisites]
    stopped = all(revocations)
    barrier = max((parse_time(at) for at in revocations if at), default=None)
    waits = [a["action_id"] for a in prerequisites]
    result = []
    for action in (*revoke, *repair):
        later = action["kind"] in _AFTER_REVOCATION
        waiting = later and not stopped
        # A repair that was reported before the revocation finished does not count.
        completed = completed_at(action)
        if later and barrier and completed and parse_time(completed) < barrier:
            completed = None
        state = "waiting" if waiting else "done" if completed else "pending"
        result.append(action | {"state": state, "after": waits if later else []})
    return result


def public_view(
    record: Record, as_of: str, reviews: ReviewRegistry | None = None
) -> dict[str, Any]:
    """What readers may know: no reasons, no embargo, nothing about hidden items.

    A page that cannot be shown for any other cause than a confirmed correction is
    only "unavailable". A hidden node is left out, also from the count.
    """
    line = Timeline(record, reviews)
    states, events = line.states(as_of), line.events(as_of, as_of)
    pages = []
    for digest, state in states.items():
        node = record.nodes.get(digest)
        if node is None or not node.public or R.CORRECTIONS_EMBARGOED.value in state.codes:
            continue
        if state.usable:
            continue
        noted = [e for e in events.get(digest, []) if e.public_note and line.confirmed(e, as_of)
                 and e.kind in ("clarification", "correction", "retraction")]  # fmt: skip
        after = record.nodes.get(state.successor or "")
        pages.append({
            "name": node.name, "status": noted[-1].kind if noted else "unavailable",
            "notes": [{"at": e.effective_at, "note": e.public_note} for e in noted],
            "successor": after.name if after and after.public and noted else None,
        })  # fmt: skip
    result = {"schema_version": "1.0", "as_of": as_of,
              "pages": sorted(pages, key=lambda p: str(p["name"]))}  # fmt: skip
    validate(result, "v1/corrections/public.schema.json")
    return result
