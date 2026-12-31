"""Replays a trace and reports what it shows about safety and about progress.

Three rules hold throughout. A witnessed disagreement keeps its exact events.
The absence of one is a statement about this trace only. Whatever the trace
does not record becomes an unresolved point that names what would settle it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from oc.consensus.fault_model import check as check_fault_model
from oc.consensus.profiles import Family, guarantees
from oc.consensus.reasons import ConsensusReason as Code
from oc.consensus.trace import Configuration, Trace
from oc.core.canonical import digest_object
from oc.core.errors import OcError
from oc.systems.catalog import Catalog

type Event = Mapping[str, Any]

EVENTS: Mapping[Family, frozenset[str]] = {
    Family.LOG: frozenset(
        ("proposed", "stored", "vote", "leader", "committed", "applied", "snapshot")
    ),
    Family.VOTES: frozenset(("proposed", "vote", "leader", "committed", "applied")),
    Family.CHECKPOINTS: frozenset(
        ("included", "removed", "vote", "tally", "justified", "finalized")
    ),
    Family.CHAIN: frozenset(("included", "removed", "finalized")),
}
ANYWHERE = frozenset(("observed", "sent", "received", "down", "recovered", "gap"))
PHASES: Mapping[Family, frozenset[str]] = {
    Family.LOG: frozenset(("ELECTION",)),
    Family.VOTES: frozenset(("ELECTION", "ACCEPT", "PREPARE", "COMMIT")),
    Family.CHECKPOINTS: frozenset(("LINK",)),
    Family.CHAIN: frozenset(),
}


QUORUM = "votes"


@dataclass(slots=True)
class Note:
    """What one event means in context."""

    summary: str
    state: str | None = None
    codes: set[Code] = field(default_factory=set)
    quorum: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class Entry:
    epoch: int
    value: str
    configuration: Configuration | None
    origin_known: bool


class Replay:
    def __init__(self, trace: Trace) -> None:
        self.trace = trace
        self.position = 0
        self.timeline: list[dict[str, Any]] = []
        self.unresolved: list[dict[str, Any]] = []
        self.witnesses: list[dict[str, Any]] = []
        self.conflicting: set[str] = set()
        self.decisions: list[int] = []
        self.reported: list[int] = []
        self.finals: list[int] = []
        self.finality_gaps: set[Code] = set()
        self.inclusions: dict[tuple[str, int, str], int] = {}
        self.values_seen = False
        self.rule_broken = False
        self.down: set[str] = set()
        self.known = set() if trace.initial is None else set(trace.initial.members)
        for event in trace.events:
            configuration = Configuration.from_dict(event.get("configuration"))
            self.known |= set() if configuration is None else configuration.members
        self.sent: dict[tuple[str, str], tuple[int, Event]] = {}
        self.received: set[tuple[str, str]] = set()
        self.reports: dict[str, tuple[int, Event]] = {}
        # property -> key -> value -> (position, node) that first showed it
        self.claims: dict[str, dict[Any, dict[str, tuple[int, str]]]] = {}

    # --- shared helpers

    def equivocated(self, node: str) -> None:
        """Two incompatible votes. An outsider has no weight, so theirs do not matter."""
        if not self.known or node in self.known:
            self.conflicting.add(node)

    def unresolve(self, code: Code, detail: str, needs: str, position: int | None = None) -> None:
        if len(detail) > 2000:  # The contract's limit; the quorum lists every name.
            detail = detail[:1997] + "..."
        item = {"code": code.value, "position": position, "detail": detail, "needs": needs}
        if item not in self.unresolved:
            self.unresolved.append(item)

    def claim(self, name: str, key: Any, value: str, node: str) -> None:
        """Record a value that must be unique for `key`. A second one is a witness."""
        seen = self.claims.setdefault(name, {}).setdefault(key, {})
        if value in seen:
            return
        seen[value] = (self.position, node)
        if len(seen) == 2:
            (one, (at_one, by_one)), (two, (at_two, by_two)) = seen.items()
            self.witnesses.append(
                {
                    "property": name,
                    "subject": key if isinstance(key, int) else list(key),
                    "values": [one, two],
                    "positions": [at_one, at_two],
                    "reported_by": [by_one, by_two],
                }
            )

    def quorum(
        self, configuration: Configuration | None, present: set[str], what: str
    ) -> tuple[dict[str, Any] | None, set[Code]]:
        if configuration is None:
            self.unresolve(
                Code.CONSENSUS_MEMBERSHIP_UNKNOWN,
                f"The members that may decide are not recorded, so {what} cannot be checked.",
                "the voting members in force at this event",
                self.position,
            )
            return None, {Code.CONSENSUS_MEMBERSHIP_UNKNOWN}
        result = configuration.check(present, self.trace.profile.two_thirds)
        if result["holds"]:
            return result, set()
        joint = len(result["groups"]) > 1 and any(group["enough"] for group in result["groups"])
        code = Code.CONSENSUS_JOINT_QUORUM_NOT_SHOWN if joint else Code.CONSENSUS_QUORUM_NOT_SHOWN
        return result, {code}

    def unsupported(self, note: Note, what: str) -> None:
        """Something reported that the recorded events do not account for."""
        if Code.CONSENSUS_MEMBERSHIP_UNKNOWN in note.codes or (
            Code.CONSENSUS_ENTRY_UNKNOWN in note.codes
        ):
            note.state = "UNRESOLVED"
        elif self.trace.complete:
            note.state = "NOT_SUPPORTED"
            self.rule_broken = True
            note.codes.add(Code.CONSENSUS_RULE_NOT_FOLLOWED)
        else:
            note.state = "UNRESOLVED"
            short = [
                f"{group['group']} at weight {group['weight']} of {group['total_weight']}, "
                f"without {', '.join(group['missing'])}"
                for group in (note.quorum or {"groups": []})["groups"]
                if not group["enough"]
            ]
            self.unresolve(
                Code.CONSENSUS_RECORDING_INCOMPLETE,
                f"{what} is reported, but the recorded events do not show a quorum"
                + (f" ({'; '.join(short)})." if short else "."),
                "the missing votes or stored entries, or a statement that the recording is "
                "complete",
                self.position,
            )

    # --- events that every profile accepts

    def on_down(self, event: Event) -> Note:
        self.down.add(event["node"])
        return Note(f"{event['node']} stops.")

    def on_recovered(self, event: Event) -> Note:
        self.down.discard(event["node"])
        self.reports.pop(event["node"], None)
        return Note(f"{event['node']} returns.")

    def on_gap(self, event: Event) -> Note:
        self.unresolve(
            Code.CONSENSUS_RECORDING_INCOMPLETE,
            "The recorder marks a gap here.",
            "the events that happened during the gap",
            self.position,
        )
        return Note("The recording has a gap.", codes={Code.CONSENSUS_RECORDING_INCOMPLETE})

    def on_sent(self, event: Event) -> Note:
        self.sent[(event["message"], event["to"])] = (self.position, event)
        return Note(f"{event['node']} sends {event['message']} to {event['to']}.")

    def on_received(self, event: Event) -> Note:
        self.received.add((event["message"], event["node"]))
        return Note(f"{event['node']} receives {event['message']}.")

    def on_observed(self, event: Event) -> Note:
        node = event["node"]
        note = Note(f"{node} is observed.", "OBSERVED")
        if event.get("online") is False:
            self.down.add(node)
        elif event.get("online"):
            self.down.discard(node)
        earlier = self.reports.get(node)
        self.reports[node] = (self.position, event)
        if earlier is None:
            return note
        then = earlier[1]
        same_time = then["at"] == event["at"]
        if event.get("commit_index", 0) > then.get("commit_index", event.get("commit_index", 0)):
            self.reported.append(self.position)
        fields = ("online", "stored_index", "commit_index", "applied_index", "configuration")
        differ = [f for f in fields if f in then and f in event and then[f] != event[f]]
        backwards = [f for f in ("commit_index", "applied_index") if f in differ] and any(
            event[f] < then[f] for f in ("commit_index", "applied_index") if f in differ
        )
        if (same_time and differ) or (backwards and then.get("online", True)):
            note.state = "CONFLICTING"
            note.codes.add(Code.CONSENSUS_OBSERVATION_CONFLICT)
            self.unresolve(
                Code.CONSENSUS_OBSERVATION_CONFLICT,
                f"Two observations of {node} disagree about {', '.join(differ)}. Both are kept.",
                "the clocks and vantage points of the two observers",
                self.position,
            )
        return note

    # --- the replay itself

    def configuration_now(self) -> Configuration | None:
        return self.trace.initial

    def finish(self) -> None:
        """Checks that need the whole trace."""

    def run(self) -> None:
        family = self.trace.profile.family
        for position, event in enumerate(self.trace.events):
            self.position = position
            kind = event["type"]
            bad_phase = kind == "vote" and event["phase"] not in PHASES[family]
            if kind not in EVENTS[family] | ANYWHERE or bad_phase:
                raise OcError(
                    Code.CONSENSUS_EVENT_INVALID,
                    "this profile gives the event no meaning",
                    where=f"/events/{self.position}",
                )
            handler: Callable[[Event], Note] = getattr(self, f"on_{kind}")
            acting = kind not in ("down", "recovered", "observed", "sent")
            stopped = acting and event.get("node") in self.down
            note = handler(event)
            if "value" in event:
                self.values_seen = True
            if stopped:
                note.codes.add(Code.CONSENSUS_OBSERVATION_CONFLICT)
                self.unresolve(
                    Code.CONSENSUS_OBSERVATION_CONFLICT,
                    f"{event['node']} acts while it is recorded as stopped.",
                    "the true time of the stop, the return or this event",
                    self.position,
                )
            self.timeline.append(
                {
                    "position": self.position,
                    "event_digest": digest_object("consensus.event", event),
                    "source_pointer": event.get("source_pointer"),
                    "at": event["at"],
                    "type": kind,
                    "summary": note.summary,
                    "state": note.state,
                    "codes": sorted(code.value for code in note.codes),
                    "quorum": note.quorum,
                }
            )
        for (message, to), (position, _) in self.sent.items():
            if (message, to) not in self.received:
                self.unresolve(
                    Code.CONSENSUS_MESSAGE_NOT_OBSERVED,
                    f"No receipt of {message} is recorded. It may be lost, late or unrecorded.",
                    f"what {to} received",
                    position,
                )
        self.finish()


class LogReplay(Replay):
    def __init__(self, trace: Trace) -> None:
        super().__init__(trace)
        self.logs: dict[str, dict[int, Entry]] = {}
        self.applied: dict[str, int] = {}
        self.origins: dict[tuple[int, int], Configuration | None] = {}
        self.votes: dict[int, dict[str, str]] = {}
        self.committed: dict[int, Entry] = {}
        self.points: set[int] = set()
        # The highest index a node took from a snapshot that nothing here accounts for.
        self.unseen: dict[str, int] = {}

    def configuration_of(self, node: str) -> tuple[Configuration | None, bool]:
        """The configuration this node uses, and whether its whole log is understood."""
        found = self.trace.initial
        changed = -1
        understood = True
        before = 0
        limit = (
            self.applied.get(node, -1)
            if self.trace.profile.takes_effect == "APPLIED"
            else max(self.logs.get(node, {}), default=-1)
        )
        for index, entry in sorted(self.logs.get(node, {}).items()):
            if index > limit:
                break
            # A partial recording can leave out entries, and one of them could
            # be a membership change.
            if index > before + 1 and not self.trace.complete:
                understood = False
            before = index
            if entry.configuration is not None:
                found, understood = entry.configuration, True
                changed = index
            elif not entry.origin_known:
                understood = False
        if self.unseen.get(node, -1) > changed:
            understood = False
        if not understood:
            self.unresolve(
                Code.CONSENSUS_ENTRY_UNKNOWN,
                f"The log of {node} has entries that are not recorded. One of them could be a "
                "membership change.",
                "the missing entries, or the members in force",
                self.position,
            )
        return found, understood

    def configuration_now(self) -> Configuration | None:
        latest = self.trace.initial
        for _, entry in sorted(self.committed.items()):
            latest = entry.configuration or latest
        return latest

    def write(self, node: str, index: int, entry: Entry) -> None:
        log = self.logs.setdefault(node, {})
        old = log.get(index)
        if old is not None and (old.epoch, old.value) != (entry.epoch, entry.value):
            for later in [i for i in log if i >= index]:
                del log[later]
        log[index] = entry

    def on_proposed(self, event: Event) -> Note:
        index, epoch = event["index"], event["epoch"]
        configuration = Configuration.from_dict(event.get("configuration"))
        self.origins[(index, epoch)] = configuration
        self.claim("one value per index and term", (index, epoch), event["value"], event["node"])
        self.write(event["node"], index, Entry(epoch, event["value"], configuration, True))
        what = "a membership change" if configuration else "a value"
        return Note(f"{event['node']} proposes {what} at index {index} in term {epoch}.")

    def on_stored(self, event: Event) -> Note:
        index, epoch = event["index"], event["entry_epoch"]
        given = Configuration.from_dict(event.get("configuration"))
        known = (index, epoch) in self.origins or given is not None
        configuration = given or self.origins.get((index, epoch))
        self.claim("one value per index and term", (index, epoch), event["value"], event["node"])
        self.write(event["node"], index, Entry(epoch, event["value"], configuration, known))
        note = Note(f"{event['node']} stores index {index} of term {epoch}.")
        if not known:
            note.codes.add(Code.CONSENSUS_ENTRY_UNKNOWN)
            self.unresolve(
                Code.CONSENSUS_ENTRY_UNKNOWN,
                f"The proposal of index {index} in term {epoch} is not recorded. It could be a "
                "membership change.",
                "the proposal, or the content type of the entry",
                self.position,
            )
        return note

    def on_vote(self, event: Event) -> Note:
        node, epoch = event["node"], event["epoch"]
        note = Note(f"{node} votes for {event['value']} in term {epoch}.", "COUNTED")
        votes = self.votes.setdefault(epoch, {})
        if votes.get(node) == event["value"]:
            note.state, note.codes = "REPEATED", {Code.CONSENSUS_DUPLICATE_VOTE}
        elif node in votes:
            note.state, note.codes = "CONFLICTING", {Code.CONSENSUS_VOTE_CONFLICT}
            self.equivocated(node)
        else:
            votes[node] = event["value"]
        return note

    def on_leader(self, event: Event) -> Note:
        node, epoch = event["node"], event["epoch"]
        self.claim("one leader per term", epoch, node, node)
        note = Note(f"{node} leads term {epoch}.", "SUPPORTED")
        voters = {n for n, choice in self.votes.get(epoch, {}).items() if choice == node}
        configuration, understood = self.configuration_of(node)
        note.quorum, note.codes = self.quorum(configuration, voters, "the election")
        if not understood:
            note.codes.add(Code.CONSENSUS_ENTRY_UNKNOWN)
        if note.codes:
            self.unsupported(note, f"The election of {node}")
        return note

    def holders(self, index: int, wanted: Entry) -> set[str]:
        """The nodes whose entry at `index` agrees in term and in value."""
        return {
            node
            for node, log in self.logs.items()
            if index in log and (log[index].epoch, log[index].value) == (wanted.epoch, wanted.value)
        }

    def on_committed(self, event: Event) -> Note:
        node, index, value = event["node"], event["index"], event["value"]
        self.claim("one committed value per index", index, value, node)
        note = Note(f"{node} reports index {index} as committed.", "SUPPORTED")
        entry = self.logs.get(node, {}).get(index)
        epoch = event.get("epoch")
        if (
            entry is None
            or epoch is None
            or entry.value != value
            or entry.epoch != event.get("entry_epoch", entry.epoch)
            or entry.epoch > epoch
        ):
            note.codes.add(Code.CONSENSUS_ENTRY_UNKNOWN)
            self.unresolve(
                Code.CONSENSUS_ENTRY_UNKNOWN,
                f"The term of the leader is not recorded, or the entry that {node} holds at index "
                f"{index} is missing or another one.",
                "the leader's term and the stored entry",
                self.position,
            )
            self.reported.append(self.position)
            self.unsupported(note, f"Commitment of index {index}")
            return note
        configuration, understood = self.configuration_of(node)
        if not understood:
            note.codes.add(Code.CONSENSUS_ENTRY_UNKNOWN)
        note.quorum, codes = self.quorum(
            configuration, self.holders(index, entry), f"commitment of index {index}"
        )
        note.codes |= codes
        if not note.codes and entry.epoch < epoch:
            # Copies of an older entry prove nothing. A later entry of the
            # leader's own term must be committed above it.
            carried = any(
                later > index
                and item.epoch == epoch
                and configuration is not None
                and configuration.check(self.holders(later, item), False)["holds"]
                for later, item in self.logs[node].items()
            )
            if not carried:
                note.codes.add(Code.CONSENSUS_PRIOR_EPOCH_ENTRY)
                note.summary += (
                    f" The entry is from term {entry.epoch}; copies alone do not commit it in "
                    f"term {epoch}."
                )
            else:
                note.summary += f" A later entry of term {epoch} commits it indirectly."
        if note.codes:
            self.reported.append(self.position)
            self.unsupported(note, f"Commitment of index {index}")
        else:
            self.committed[index] = entry
            self.decisions.append(self.position)
            self.finals.append(self.position)
        return note

    def on_applied(self, event: Event) -> Note:
        node, index = event["node"], event["index"]
        # Applying a value says that it is committed.
        self.claim("one committed value per index", index, event["value"], node)
        self.applied[node] = max(index, self.applied.get(node, -1))
        note = Note(f"{node} applies index {index}.")
        if not any(done >= index for done in self.committed):
            note.state = "UNRESOLVED"
            note.codes.add(Code.CONSENSUS_NO_DECISION_RECORDED)
        return note

    def on_snapshot(self, event: Event) -> Note:
        node, index = event["node"], event["index"]
        note = Note(f"{node} installs a snapshot up to index {index}.")
        for done, entry in self.committed.items():
            if done <= index:
                self.write(node, done, entry)
        self.applied[node] = max(index, self.applied.get(node, -1))
        if not any(done >= index for done in self.committed):
            note.state = "UNRESOLVED"
            note.codes.add(Code.CONSENSUS_ENTRY_UNKNOWN)
            self.unseen[node] = max(index, self.unseen.get(node, -1))
            self.unresolve(
                Code.CONSENSUS_ENTRY_UNKNOWN,
                f"The snapshot reaches index {index}, which is not shown to be committed.",
                "the commitment that the snapshot rests on",
                self.position,
            )
        return note

    def on_observed(self, event: Event) -> Note:
        note = super().on_observed(event)
        following = self.trace.events[self.position + 1 :][:1]
        last = not following or (following[0]["type"], following[0]["at"]) != (
            "observed",
            event["at"],
        )
        if last:
            self.progress_point(event["at"], note)
        return note

    def progress_point(self, at: int, note: Note) -> None:
        """Explain why the highest stored index is not committed at this moment."""
        now = {n: e for n, (_, e) in self.reports.items() if e["at"] == at and "stored_index" in e}
        reporting = {n: e for n, e in now.items() if n not in self.down and "configuration" in e}
        if not reporting:
            return
        top = max(e["stored_index"] for e in reporting.values())
        done = max(e.get("commit_index", 0) for e in reporting.values())
        # Members can use different configurations during a change. Take the one
        # that the furthest member reports.
        leader = max(reporting, key=lambda n: (reporting[n].get("applied_index", 0), n))
        configuration = Configuration.from_dict(reporting[leader]["configuration"])
        if configuration is None or done >= top:
            return
        have = {n for n, e in now.items() if e["stored_index"] >= top}
        note.quorum, codes = self.quorum(configuration, have, f"index {top}")
        note.codes |= codes
        note.state = "WAITING" if codes else "ENOUGH_COPIES"
        for group in (note.quorum or {"groups": []})["groups"]:
            if group["enough"] or top in self.points:
                continue
            up = [name for name in group["missing"] if name not in self.down]
            self.unresolve(
                next(iter(codes)),
                f"At time {at}, index {top} is stored by {group['weight']} of "
                f"{group['total_weight']} {group['group']}. Not shown to hold it: "
                f"{', '.join(group['missing'])}; of these, {', '.join(up) or 'none'} reachable.",
                f"copies on more than half of the {group['group']}",
                self.position,
            )
        if codes:
            self.points.add(top)


class VoteReplay(Replay):
    def __init__(self, trace: Trace) -> None:
        super().__init__(trace)
        self.votes: dict[tuple[int, int, str], dict[str, set[str]]] = {}
        self.certified: dict[int, set[str]] = {}
        self.said: list[tuple[int, str, int, str]] = []

    def say(self, event: Event) -> None:
        """Keep a member's report until every conflicting vote is known."""
        self.said.append((self.position, event["node"], event["index"], event["value"]))

    def finish(self) -> None:
        # The reports of a faulty member say nothing if members may be Byzantine.
        ignored = self.conflicting if self.trace.model["fault_model"] == "BYZANTINE" else set[str]()
        for position, node, index, value in self.said:
            if node == QUORUM or node not in ignored:
                self.position = position
                self.claim("one decided value per position", index, value, node)

    def on_proposed(self, event: Event) -> Note:
        return Note(
            f"{event['node']} proposes a value for position {event['index']} in "
            f"{self.trace.profile.epoch_name} {event['epoch']}."
        )

    def on_leader(self, event: Event) -> Note:
        return Note(f"{event['node']} leads {self.trace.profile.epoch_name} {event['epoch']}.")

    def on_vote(self, event: Event) -> Note:
        node, value, index = event["node"], event["value"], event["index"]
        chosen = self.trace.profile
        note = Note(
            f"{node} votes {event['phase']} for {value} at position {index} in "
            f"{chosen.epoch_name} {event['epoch']}.",
            "COUNTED",
        )
        votes = self.votes.setdefault((index, event["epoch"], event["phase"]), {})
        own = votes.setdefault(node, set())
        if value in own:
            note.state, note.codes = "REPEATED", {Code.CONSENSUS_DUPLICATE_VOTE}
            return note
        if own:
            note.state, note.codes = "CONFLICTING", {Code.CONSENSUS_VOTE_CONFLICT}
            self.equivocated(node)
        own.add(value)
        configuration = self.trace.initial
        if configuration is not None and node not in configuration.members:
            note.state = "NOT_COUNTED"
            note.codes.add(Code.CONSENSUS_NOT_A_VOTER)
        if event["phase"] != chosen.phase:
            return note
        present = {name for name, values in votes.items() if value in values}
        note.quorum, codes = self.quorum(configuration, present, "the vote")
        if codes:
            # Too few votes so far is the normal state of a vote in progress.
            note.codes |= codes & {Code.CONSENSUS_MEMBERSHIP_UNKNOWN}
        elif value not in self.certified.setdefault(index, set()):
            self.certified[index].add(value)
            self.said.append((self.position, QUORUM, index, value))
            self.decisions.append(self.position)
            self.finals.append(self.position)
            note.summary += " A quorum is reached."
        return note

    def on_committed(self, event: Event) -> Note:
        node, index, value = event["node"], event["index"], event["value"]
        note = Note(f"{node} reports {value} as decided at position {index}.", "SUPPORTED")
        self.say(event)
        if value not in self.certified.get(index, ()):
            best: set[str] = set()
            config = self.trace.initial
            if config is not None:
                for (at, _, phase), votes in self.votes.items():
                    if at != index or phase != self.trace.profile.phase:
                        continue
                    present = {name for name, values in votes.items() if value in values}
                    if config.weight(present) > config.weight(best):
                        best = present
            note.quorum, note.codes = self.quorum(config, best, "the decision")
            self.reported.append(self.position)
            self.unsupported(note, f"A decision at position {index}")
        return note

    def on_applied(self, event: Event) -> Note:
        self.say(event)
        return Note(f"{event['node']} applies position {event['index']}.")


class CheckpointReplay(Replay):
    def __init__(self, trace: Trace) -> None:
        super().__init__(trace)
        self.weights: dict[tuple[int, str, int, str], int] = {}
        self.strong: dict[tuple[int, str, int, str], int] = {}
        self.cast: dict[str, set[tuple[int, str, int, str]]] = {}
        self.justified: set[tuple[int, str]] = set()
        self.final: set[tuple[int, str]] = set()
        self.tallies: dict[int, bool] = {}

    def on_included(self, event: Event) -> Note:
        self.inclusions[(event["node"], event["index"], event["value"])] = self.position
        return Note(
            f"{event['node']} sees {event['value']} in the block at height {event['index']}.",
            "INCLUDED",
            {Code.CONSENSUS_NOT_FINALITY},
        )

    def on_removed(self, event: Event) -> Note:
        self.inclusions = {
            key: position
            for key, position in self.inclusions.items()
            if (key[0], key[2]) != (event["node"], event["value"])
        }
        return Note(f"{event['node']} no longer sees {event['value']} in its chain.", "REMOVED")

    def on_vote(self, event: Event) -> Note:
        node = event["node"]
        link = (event["source_epoch"], event["source_value"], event["epoch"], event["value"])
        note = Note(f"{node} links epoch {link[0]} to epoch {link[2]}.", "COUNTED")
        own = self.cast.setdefault(node, set())
        if link in own:
            note.state, note.codes = "REPEATED", {Code.CONSENSUS_DUPLICATE_VOTE}
            return note
        for other in own:
            around = (other[0] < link[0] and link[2] < other[2]) or (
                link[0] < other[0] and other[2] < link[2]
            )
            if other[2] == link[2] or around:
                note.state = "CONFLICTING"
                note.codes.add(Code.CONSENSUS_VOTE_CONFLICT)
                self.equivocated(node)
        own.add(link)
        configuration = self.trace.initial
        if configuration is not None and node not in configuration.members:
            note.state = "NOT_COUNTED"
            note.codes.add(Code.CONSENSUS_NOT_A_VOTER)
        if configuration is None:
            note.quorum, codes = self.quorum(None, set(), "the link")
            note.codes |= codes
            return note
        share = configuration.weights or dict.fromkeys(configuration.voters, 1)
        self.weights[link] = self.weights.get(link, 0) + share.get(node, 0)
        total = configuration.weight(configuration.voters)
        if link not in self.strong and total > 0 and 3 * self.weights[link] >= 2 * total:
            self.strong[link] = self.position
            self.settle()
        if link in self.strong:
            source = link[:2]
            if source[0] != 0 and source not in self.justified:
                note.codes.add(Code.CONSENSUS_SOURCE_NOT_JUSTIFIED)
                note.summary += " It has two thirds, but its source is not justified."
            else:
                note.summary += " The link has two thirds of the weight."
        return note

    def settle(self) -> None:
        """Apply the justification and finalization rules until nothing changes."""
        if self.trace.profile.profile_id == "ethereum-phase0":
            # Phase 0 uses canonical checkpoint roots and justification bits.
            # A set of links, even at consecutive epochs, cannot supply that state.
            return
        changed = True
        while changed:
            changed = False
            for link in self.strong:
                source, target = link[:2], link[2:]
                if source[0] != 0 and source not in self.justified:
                    continue
                if target not in self.justified:
                    self.justified.add(target)
                    changed = True
                if target[0] == source[0] + 1 and source not in self.final:
                    self.final.add(source)
                    if source[0] != 0:
                        self.claim(
                            "one finalized checkpoint per epoch", source[0], source[1], "votes"
                        )
                        self.decisions.append(self.position)
                        self.finals.append(self.position)

    def finish(self) -> None:
        if self.trace.profile.profile_id == "ethereum-phase0" and (self.strong or self.reported):
            self.finality_gaps.add(Code.CONSENSUS_CHECKPOINT_CONTEXT_UNKNOWN)
            self.unresolve(
                Code.CONSENSUS_CHECKPOINT_CONTEXT_UNKNOWN,
                "The trace does not establish Phase 0 checkpoint ancestry or justification state.",
                "the canonical checkpoint roots, justification bits and corresponding state",
                min((*self.strong.values(), *self.reported)),
            )
        roots: dict[str, int] = {}
        for (epoch, root, _, _), position in self.strong.items():
            if epoch == 0:
                roots.setdefault(root, position)
        if len(roots) > 1:
            self.finality_gaps.add(Code.CONSENSUS_CHECKPOINT_ANCHOR_CONFLICT)
            self.unresolve(
                Code.CONSENSUS_CHECKPOINT_ANCHOR_CONFLICT,
                "Supermajority links name incompatible epoch-zero anchors.",
                "the trusted initial checkpoint and which links descend from it",
                sorted(roots.values())[1],
            )

    def on_tally(self, event: Event) -> Note:
        enough = 3 * event["weight"] >= 2 * event["total_weight"]
        self.tallies[event["epoch"]] = enough or self.tallies.get(event["epoch"], False)
        return Note(
            f"Target votes for epoch {event['epoch']}: {event['weight']} of "
            f"{event['total_weight']}.",
            "TWO_THIRDS" if enough else "BELOW_TWO_THIRDS",
        )

    def report(self, event: Event, shown: bool, tallies: Iterable[int], what: str) -> Note:
        epoch = event["epoch"]
        note = Note(f"Epoch {epoch} is reported as {what}.", "SUPPORTED")
        if shown:
            return note
        self.reported.append(self.position)
        if all(self.tallies.get(item, False) for item in tallies):
            note.state = "MATCHES_TALLY"
            self.unresolve(
                Code.CONSENSUS_RECORDING_INCOMPLETE,
                f"The vote totals fit the report that epoch {epoch} is {what}, but the source of "
                "each vote is not recorded.",
                "the source and target checkpoint of each vote",
                self.position,
            )
            return note
        note.codes.add(Code.CONSENSUS_QUORUM_NOT_SHOWN)
        self.unsupported(note, f"That epoch {epoch} is {what}")
        return note

    def on_justified(self, event: Event) -> Note:
        shown = (event["epoch"], event.get("value")) in self.justified
        return self.report(event, shown, (event["epoch"],), "justified")

    def on_finalized(self, event: Event) -> Note:
        epoch, value = event["epoch"], event.get("value")
        if value is not None:
            self.claim("one finalized checkpoint per epoch", epoch, value, "report")
        shown = (epoch, value) in self.final
        return self.report(event, shown, (epoch, epoch + 1), "finalized")


class ChainReplay(CheckpointReplay):
    """Inclusion only. These protocols define no event after which a block is final."""

    def on_finalized(self, event: Event) -> Note:
        return Note(
            f"Epoch {event['epoch']} is reported as finalized. This protocol has no such event.",
            "NOT_DEFINED",
            {Code.CONSENSUS_NOT_FINALITY},
        )


REPLAYS: Mapping[Family, type[Replay]] = {
    Family.LOG: LogReplay,
    Family.VOTES: VoteReplay,
    Family.CHECKPOINTS: CheckpointReplay,
    Family.CHAIN: ChainReplay,
}


def _codes(codes: Iterable[Code]) -> list[str]:
    return sorted({code.value for code in codes})


def _faults(replay: Replay) -> tuple[set[Code], int | None]:
    """How the witnessed contradictions relate to the stated fault assumption."""
    if not replay.conflicting:
        return set(), 0
    model, members = replay.trace.model, replay.trace.initial
    weight = None if members is None else members.weight(replay.conflicting)
    if model["fault_model"] == "CRASH":
        return {Code.CONSENSUS_FAULT_MODEL_CONTRADICTED}, weight
    if model["fault_model"] is None:
        return {Code.CONSENSUS_FAULT_MODEL_UNKNOWN}, weight
    if model["max_faulty"] is None or weight is None:
        return {Code.CONSENSUS_FAULT_BOUND_UNKNOWN}, weight
    return (
        {Code.CONSENSUS_FAULT_BOUND_EXCEEDED} if weight > model["max_faulty"] else set()
    ), weight


def _safety(replay: Replay, faults: set[Code]) -> dict[str, Any]:
    codes = set(faults)
    outside = {Code.CONSENSUS_FAULT_MODEL_CONTRADICTED, Code.CONSENSUS_FAULT_BOUND_EXCEEDED}
    if not replay.trace.complete:
        codes.add(Code.CONSENSUS_RECORDING_INCOMPLETE)
    if replay.rule_broken:
        codes.add(Code.CONSENSUS_RULE_NOT_FOLLOWED)
    if replay.witnesses:
        if codes & outside:
            state = "DISAGREEMENT_OUTSIDE_MODEL"
        elif faults:
            state = "UNRESOLVED"
        else:
            state = "VIOLATION_WITNESSED"
    else:
        if not replay.values_seen:
            codes.add(Code.CONSENSUS_VALUES_NOT_RECORDED)
        if faults or not replay.values_seen:
            state = "UNRESOLVED"
        else:
            state = "NO_VIOLATION_OBSERVED"
            codes.add(Code.CONSENSUS_FINITE_TRACE)
            if not replay.decisions:
                codes.add(Code.CONSENSUS_NO_DECISION_RECORDED)
    return {
        "state": state,
        "witnesses": replay.witnesses,
        "reason_codes": _codes(codes),
        "scope": "The events of this trace, under its stated model.",
    }


def _timing_gap(replay: Replay, found: Catalog) -> Code | None:
    timing = replay.trace.model["timing"]
    if timing is None:
        replay.unresolve(
            Code.CONSENSUS_TIMING_UNKNOWN,
            "The timing model is not stated, so no progress guarantee can be applied.",
            "the timing assumption and the period in which it held",
        )
        return Code.CONSENSUS_TIMING_UNKNOWN
    levels = {"ASYNCHRONOUS": 0, "PARTIAL_SYNCHRONY": 1, "SYNCHRONOUS": 2}
    required = found.card(replay.trace.profile.card_id).facets["progress_timing"].values
    if len(required) == 1 and required[0] in levels and levels[timing] < levels[required[0]]:
        replay.unresolve(
            Code.CONSENSUS_TIMING_UNSUPPORTED,
            "The declared timing is weaker than the catalogued progress assumption.",
            "evidence for the timing condition and the period where it applies",
        )
        return Code.CONSENSUS_TIMING_UNSUPPORTED
    return None


def _progress(replay: Replay, found: Catalog) -> dict[str, Any]:
    codes = {Code.CONSENSUS_FINITE_TRACE}
    if (gap := _timing_gap(replay, found)) is not None:
        codes.add(gap)
    members = replay.configuration_now()
    if not replay.decisions:
        codes.add(Code.CONSENSUS_NO_DECISION_RECORDED)
    family = replay.trace.profile.family
    if members is not None and family is not Family.CHAIN:
        up = members.members - replay.down
        if not members.check(
            up, replay.trace.profile.two_thirds, inclusive=family is Family.CHECKPOINTS
        )["holds"]:
            codes.add(Code.CONSENSUS_QUORUM_UNAVAILABLE)
    if replay.decisions:
        state = "DECISION_OBSERVED"
    else:
        state = "DECISION_REPORTED" if replay.reported else "NO_DECISION_OBSERVED"
    return {
        "state": state,
        "liveness": "NOT_ESTABLISHED",
        "positions": sorted(set(replay.decisions or replay.reported)),
        "reason_codes": _codes(codes),
        "scope": "OBSERVED: the recorded events account for it. REPORTED: a member says so.",
    }


def _finality(replay: Replay, faults: set[Code]) -> dict[str, Any]:
    positions: Iterable[int]
    codes: set[Code]
    if replay.finality_gaps:
        state, positions, codes = (
            "UNRESOLVED",
            replay.finals or replay.reported,
            (replay.finality_gaps | faults),
        )
        if isinstance(replay, CheckpointReplay):
            positions = [*positions, *replay.strong.values()]
    elif replay.finals and (faults or replay.witnesses or replay.rule_broken):
        # The rule was met, but the model that gives it meaning is absent or broken.
        state, positions, codes = "UNRESOLVED", replay.finals, set(faults)
        if replay.rule_broken:
            codes.add(Code.CONSENSUS_RULE_NOT_FOLLOWED)
        if replay.witnesses:
            codes.add(Code.CONSENSUS_DECISION_CONFLICT)
    elif replay.finals:
        state, positions, codes = "FINAL_UNDER_MODEL", replay.finals, set()
    elif replay.inclusions:
        state, positions = "INCLUDED_ONLY", replay.inclusions.values()
        codes = {Code.CONSENSUS_NOT_FINALITY}
    elif replay.trace.profile.family is Family.CHAIN:
        state, positions, codes = "NOT_DEFINED", [], {Code.CONSENSUS_NOT_FINALITY}
    else:
        state, positions = "NOT_OBSERVED", []
        codes = {Code.CONSENSUS_NO_DECISION_RECORDED}
    return {
        "state": state,
        "kind": replay.trace.profile.finality_kind,
        "positions": sorted(set(positions)),
        "reason_codes": _codes(codes),
    }


def _missing_assumptions(replay: Replay) -> set[Code]:
    source = replay.trace.document["provenance"]
    missing: set[Code] = set()
    if source["kind"] == "RECORDED" and source["implementation_version"] is None:
        replay.unresolve(
            Code.CONSENSUS_VERSION_UNKNOWN,
            "The recording does not name the version that produced it.",
            "the version of the implementation",
        )
        missing.add(Code.CONSENSUS_VERSION_UNKNOWN)
    if source["kind"] == "RECORDED" and "revision" not in source["source"]:
        replay.unresolve(
            Code.CONSENSUS_SOURCE_REVISION_UNKNOWN,
            "The recorded source lacks a revision.",
            "the source's exact revision",
        )
        missing.add(Code.CONSENSUS_SOURCE_REVISION_UNKNOWN)
    return missing


def analyze(trace: Trace, found: Catalog) -> dict[str, Any]:
    replay = REPLAYS[trace.profile.family](trace)
    replay.run()
    faults, weight = _faults(replay)
    gaps, maximum = check_fault_model(trace)
    for gap in gaps:
        replay.unresolve(gap.code, gap.detail, gap.needs, gap.position)
    prerequisites = {gap.code for gap in gaps} | _missing_assumptions(replay)
    faults |= prerequisites
    return {
        "schema_version": "1.0",
        "trace_id": trace.document["trace_id"],
        "trace_digest": trace.digest,
        "catalog_digest": found.digest,
        "evidence_digest": found.sources.digest,
        "profile": trace.profile.profile_id,
        "provenance": trace.document["provenance"],
        "model": trace.model,
        "recording": trace.document["recording"],
        "timeline": replay.timeline,
        "safety": _safety(replay, faults | replay.finality_gaps),
        "progress": _progress(replay, found),
        "finality": _finality(replay, faults),
        "faults": {
            "conflicting_voters": sorted(replay.conflicting),
            "weight": weight,
            "required_model": trace.profile.fault_rule.model,
            "maximum_supported": maximum,
            "reason_codes": _codes(faults),
        },
        "unresolved": replay.unresolved,
        "guarantees": guarantees(found, trace.profile),
        "conformance": "NOT_ASSESSED",
    }
