"""The trace contract and the rules its schema cannot express."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from oc.consensus.profiles import Family, Profile, profile
from oc.consensus.reasons import ConsensusReason
from oc.core.canonical import digest_object
from oc.core.contracts import check_version
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.systems import quorum

CONTRACT = "v1/consensus/trace.schema.json"

REQUIRED: Mapping[str, frozenset[str]] = {
    kind: frozenset(members.split())
    for kind, members in {
        "proposed": "node epoch index value",
        "stored": "node index entry_epoch value",
        "vote": "node epoch phase value",
        "leader": "node epoch",
        "committed": "node index value",
        "applied": "node index value",
        "included": "node index value",
        "removed": "node value",
        "justified": "epoch",
        "finalized": "epoch",
        "tally": "epoch weight total_weight",
        "observed": "node",
        "sent": "message node to",
        "received": "message node",
        "down": "node",
        "recovered": "node",
        "snapshot": "node index",
        "gap": "detail",
    }.items()
}
OPTIONAL: Mapping[str, frozenset[str]] = {
    kind: frozenset(members.split())
    for kind, members in {
        "proposed": "configuration",
        "stored": "configuration",
        "vote": "index source_epoch source_value",
        "committed": "epoch entry_epoch",
        "included": "epoch",
        "justified": "value",
        "finalized": "value",
        "observed": ("observer online stored_index commit_index applied_index configuration epoch"),
    }.items()
}


@dataclass(frozen=True, slots=True)
class Configuration:
    """Voting members. `outgoing` is non-empty while two sets must both agree."""

    voters: frozenset[str]
    outgoing: frozenset[str] = frozenset()
    learners: frozenset[str] = frozenset()
    weights: Mapping[str, int] | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> Configuration | None:
        if data is None:
            return None
        found = cls(
            frozenset(data["voters"]),
            frozenset(data["outgoing"]),
            frozenset(data["learners"]),
            data["weights"] or None,
        )
        members = found.voters | found.outgoing
        if found.learners & members or (found.weights and set(found.weights) != members):
            raise OcError(
                ConsensusReason.CONSENSUS_CONFIGURATION_INVALID,
                "a learner votes, or the weights do not match the voters",
            )
        return found

    @property
    def members(self) -> frozenset[str]:
        return self.voters | self.outgoing

    def weight(self, names: frozenset[str] | set[str]) -> int:
        known = self.members & names
        return sum((self.weights or dict.fromkeys(known, 1))[name] for name in known)

    def check(
        self, present: frozenset[str] | set[str], two_thirds: bool, *, inclusive: bool = False
    ) -> dict[str, Any]:
        """Is `present` a quorum of every set that must agree?"""
        groups = []
        for role, members in (("voters", self.voters), ("outgoing", self.outgoing)):
            if not members:
                continue
            weights = {name: (self.weights or {}).get(name, 1) for name in members}
            if inclusive:
                enough = quorum.at_least_two_thirds(present, weights)
                rule = "at least two thirds"
            elif two_thirds:
                enough = quorum.more_than_two_thirds(present, weights)
                rule = "more than two thirds"
            else:
                enough = 2 * sum(weights[n] for n in members & present) > sum(weights.values())
                rule = "more than half"
            groups.append(
                {
                    "group": role,
                    "rule": rule,
                    "present": sorted(members & present),
                    "missing": sorted(members - present),
                    "weight": sum(weights[name] for name in members & present),
                    "total_weight": sum(weights.values()),
                    "enough": enough,
                }
            )
        return {
            "holds": bool(groups) and all(group["enough"] for group in groups),
            "groups": groups,
        }


@dataclass(frozen=True, slots=True)
class Trace:
    document: Mapping[str, Any]
    profile: Profile
    initial: Configuration | None
    events: tuple[Mapping[str, Any], ...]

    @classmethod
    def from_dict(cls, document: Any) -> Trace:
        check_version(document)
        validate(document, CONTRACT)
        chosen = profile(document["profile"])
        source = document["provenance"]
        recorded = source["kind"] == "RECORDED"
        if recorded and None in (
            source["implementation"],
            source["source"],
        ):
            raise OcError(
                ConsensusReason.CONSENSUS_PROVENANCE_INVALID,
                "a recorded trace needs its implementation and exact source",
                where="/provenance",
            )
        previous = 0
        for position, event in enumerate(document["events"]):
            _check_event(event, position, chosen)
            if event["at"] < previous:
                raise _invalid(position, "events are not in time order")
            previous = event["at"]
        return cls(
            document,
            chosen,
            Configuration.from_dict(document["model"]["initial_configuration"]),
            tuple(document["events"]),
        )

    @property
    def digest(self) -> str:
        return digest_object("consensus.trace", self.document)

    @property
    def model(self) -> Mapping[str, Any]:
        model: Mapping[str, Any] = self.document["model"]
        return model

    @property
    def complete(self) -> bool:
        return self.document["recording"] == "COMPLETE" and all(
            event["type"] != "gap" for event in self.events
        )


def _invalid(position: int, detail: str) -> OcError:
    return OcError(ConsensusReason.CONSENSUS_EVENT_INVALID, detail, where=f"/events/{position}")


def _check_event(event: Mapping[str, Any], position: int, chosen: Profile) -> None:
    kind = event["type"]
    members = event.keys() - {"type", "at", "source_pointer"}
    if not REQUIRED[kind] <= members <= REQUIRED[kind] | OPTIONAL.get(kind, frozenset()):
        raise _invalid(position, "an event lacks a member it needs or has one it cannot use")
    Configuration.from_dict(event.get("configuration"))
    if kind == "vote":
        if event["phase"] == "LINK" and not {"source_epoch", "source_value"} <= members:
            raise _invalid(position, "a link vote names its source")
        if chosen.family is Family.VOTES and "index" not in members:
            raise _invalid(position, "a vote names the position it decides")
        if event["phase"] == "LINK" and event["source_epoch"] >= event["epoch"]:
            raise _invalid(position, "a link goes forward")
    if kind == "tally" and event["weight"] > event["total_weight"]:
        raise _invalid(position, "a tally exceeds its total")
