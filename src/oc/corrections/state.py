"""Whether a version may be used in a fresh answer.

Doubt works at once and trust needs a receipt. An unconfirmed event already stops
the use of its target; only a confirmed one names a replacement or ends an embargo.
"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, replace

from oc.core.contracts import parse_time
from oc.core.errors import OcError
from oc.core.interfaces import ReviewRegistry
from oc.corrections.log import CONFIRMED_BY, Event, Link, Node, Record, Span
from oc.corrections.reasons import CorrectionsReason as R
from oc.review.policy import DECISIONS

USABLE = frozenset({"current", "recheck"})


@dataclass(frozen=True, slots=True)
class State:
    """`via` leads from the changed node to this one. `state` is one of

    current, recheck (usable, a person should read it again), stale, replaced,
    embargoed, suspended, withdrawn, unknown.
    """

    state: str = "current"
    codes: tuple[str, ...] = ()
    successor: str | None = None
    via: tuple[str, ...] = ()

    @property
    def usable(self) -> bool:
        return self.state in USABLE


def _touches(link: Link, spans: tuple[Span, ...]) -> bool:
    """Without two known spans the whole is affected."""
    if link.span is None or not spans:
        return True
    first, last = link.span
    return any(a <= last and first <= b for a, b in spans)


class Timeline:
    """States at a time (`as_of`), from what was recorded by another (`known_at`).

    A correction may take effect before it was recorded. An answer given in between
    was right by what was known, and is wrong by what is known now.
    """

    def __init__(self, record: Record, reviews: ReviewRegistry | None = None) -> None:
        self.record, self._reviews = record, reviews or record
        self._dependents: dict[str, list[tuple[Node, Link]]] = defaultdict(list)
        for node in record.nodes.values():
            for link in node.depends_on:
                self._dependents[link.digest].append((node, link))

    def confirmed(self, event: Event, known_at: str) -> bool:
        now = parse_time(known_at)
        return event.receipt is not None and any(
            d.receipt_digest == event.receipt
            and d.subject_digest == event.digest
            and d.decision_type == CONFIRMED_BY[event.kind]
            and d.role in DECISIONS[CONFIRMED_BY[event.kind]].roles
            and parse_time(event.recorded_at) <= parse_time(d.decided_at) <= now
            and (d.expires is None or parse_time(d.expires) > now)
            for d in self._reviews.decisions(event.digest, known_at)
        )

    def events(self, as_of: str, known_at: str) -> dict[str, list[Event]]:
        now, known = parse_time(as_of), parse_time(known_at)
        found: dict[str, list[Event]] = defaultdict(list)
        for event in self.record.events:
            if parse_time(event.recorded_at) <= known and parse_time(event.effective_at) <= now:
                found[event.target].append(event)
        return found

    def _embargoed(self, node: Node | None, events: list[Event], as_of: str, known: str) -> bool:
        """An embargo is extended by anyone and shortened only with a receipt."""
        never = "9999-12-31T23:59:59Z"
        until = node.embargo_until if node else None
        for event in events:
            if event.kind == "embargo_change":
                new = event.embargo_until or never
                if self.confirmed(event, known) or until is None:
                    until = new
                else:
                    until = max(until, new, key=parse_time)
        return until is not None and parse_time(until) > parse_time(as_of)

    def _direct(self, digest: str, events: list[Event], as_of: str, known: str) -> State:
        node = self.record.nodes.get(digest)
        changes = [e for e in events if e.kind != "embargo_change"]
        sure = [e for e in changes if self.confirmed(e, known)]
        codes = set()
        if len(sure) < len(changes):
            codes.add(R.CORRECTIONS_RECEIPT_MISSING.value)
        for event in sure:
            if event.kind == "retraction":
                codes.add(R.CORRECTIONS_RETRACTED.value)
            elif event.kind == "source_withdrawal":
                codes.add(R.CORRECTIONS_WITHDRAWN.value)
        gone = codes - {R.CORRECTIONS_RECEIPT_MISSING.value}
        successors = {e.successor for e in sure if e.successor}
        if self._embargoed(node, events, as_of, known):
            codes.add(R.CORRECTIONS_EMBARGOED.value)
        if len(successors) > 1:
            codes.add(R.CORRECTIONS_SUCCESSORS_DIFFER.value)
        elif any(
            e.kind in ("clarification", "correction", "supersession") for e in changes
        ) and not any(e.successor for e in changes):
            codes.add(R.CORRECTIONS_SUCCESSOR_MISSING.value)
        successor = successors.pop() if len(successors) == 1 else None
        if gone:
            state = "withdrawn"
        elif changes and (len(sure) < len(changes) or successor is None):
            state = "suspended"
        elif R.CORRECTIONS_EMBARGOED.value in codes:
            state = "embargoed"
        elif changes:
            state = "replaced"
            codes.add(R.CORRECTIONS_REPLACED.value)
        elif node is None or (
            node.kind == "summary" and not any(link.relies for link in node.depends_on)
        ):
            state = "unknown"
            codes.add(R.CORRECTIONS_DEPENDENCY_UNKNOWN.value)
        else:
            state = "current"
        return State(state, tuple(sorted(codes)), successor if state == "replaced" else None)

    def states(self, as_of: str, known_at: str | None = None) -> dict[str, State]:
        """The state of every node, and of every digest that an event or link names."""
        known = known_at or as_of
        events = self.events(as_of, known)
        names = {*self.record.nodes, *events, *self._dependents}
        names |= {e.successor for found in events.values() for e in found if e.successor}
        states = {d: self._direct(d, events.get(d, []), as_of, known) for d in sorted(names)}
        scopes: dict[str, tuple[Span, ...]] = {}
        for digest, state in states.items():
            if state.usable:
                continue
            changes = events.get(digest, [])
            partial = (
                state.state in ("replaced", "suspended")
                and digest in self.record.nodes
                and R.CORRECTIONS_EMBARGOED.value not in state.codes
                and changes
                and all(e.kind in ("clarification", "correction") and e.affected for e in changes)
            )
            scopes[digest] = (
                tuple(span for event in changes for span in event.affected) if partial else ()
            )
        queue = deque(scopes)
        while queue:
            digest = queue.popleft()
            origin = states[digest]
            spans = scopes[digest]
            for node, link in self._dependents.get(digest, ()):
                before = states[node.digest]
                path = (*(origin.via or (digest,)), node.digest)
                if (link.relies and _touches(link, spans)) or node.kind == "summary":
                    # Losing a dependency invalidates the dependent's whole basis.
                    # This can widen an already queued partial correction.
                    if node.digest not in scopes or scopes[node.digest]:
                        code = R.CORRECTIONS_DEPENDENCY_CHANGED.value
                        states[node.digest] = replace(
                            before,
                            state="stale" if before.usable else before.state,
                            codes=tuple(sorted({*before.codes, code})),
                            via=path,
                        )
                        scopes[node.digest] = ()
                        queue.append(node.digest)
                elif before.state == "current":
                    states[node.digest] = State("recheck", before.codes, None, path)
        return self._follow(states)

    @staticmethod
    def _follow(states: dict[str, State]) -> dict[str, State]:
        """Replace each successor by the last one in its chain, if that is usable."""
        result = {}
        for digest, state in states.items():
            seen, last, code = {digest}, state.successor, None
            while last and not states[last].usable:
                if last in seen:
                    code = R.CORRECTIONS_SUCCESSOR_LOOP
                    break
                seen.add(last)
                if states[last].successor is None:
                    code = R.CORRECTIONS_SUCCESSOR_NOT_CURRENT
                    break
                last = states[last].successor
            if code:
                codes = tuple(sorted({*state.codes, code.value}))
                state = replace(state, successor=None, codes=codes)
            elif last:
                state = replace(state, successor=last)
            result[digest] = state
        return result

    def require_usable(self, digest: str, as_of: str, known_at: str) -> None:
        """Call this before anything from this version enters a fresh answer."""
        state = self.states(as_of, known_at).get(digest)
        if state is None or digest not in self.record.nodes:
            raise OcError(R.CORRECTIONS_NODE_UNKNOWN, "no node has this digest")
        if not state.usable:
            raise OcError(R.CORRECTIONS_NOT_CURRENT, "this version may not be used now")
