"""How to read a trace of each protocol, and the cards its guarantees come from."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from oc.consensus.reasons import ConsensusReason
from oc.core.errors import OcError
from oc.systems.catalog import Catalog, compare


class Family(StrEnum):
    LOG = "LOG"  # a leader replicates indexed entries
    VOTES = "VOTES"  # a decision needs a quorum of votes in one epoch
    CHECKPOINTS = "CHECKPOINTS"  # links between checkpoints justify and finalize
    CHAIN = "CHAIN"  # blocks are included and may be removed


class FaultRule(StrEnum):
    CRASH_MAJORITY = "CRASH_MAJORITY"
    BYZANTINE_MEMBERS = "BYZANTINE_MEMBERS"
    BYZANTINE_WEIGHT = "BYZANTINE_WEIGHT"
    INCLUSION_ONLY = "INCLUSION_ONLY"

    @property
    def model(self) -> str | None:
        if self is FaultRule.INCLUSION_ONLY:
            return None
        return "CRASH" if self is FaultRule.CRASH_MAJORITY else "BYZANTINE"

    def maximum(self, total: int) -> int:
        """Largest in-model bound for a nonempty voting group."""
        divisor = 2 if self is FaultRule.CRASH_MAJORITY else 3
        return (total - 1) // divisor


@dataclass(frozen=True, slots=True)
class Profile:
    """`takes_effect` is when a node starts to use a configuration entry."""

    profile_id: str
    family: Family
    card_id: str
    epoch_name: str
    phase: str | None = None
    two_thirds: bool = False
    takes_effect: str = "STORED"
    implementation: str | None = None
    fault_rule: FaultRule = FaultRule.CRASH_MAJORITY

    @property
    def finality_kind(self) -> str:
        return {
            Family.LOG: "DETERMINISTIC",
            Family.VOTES: "DETERMINISTIC",
            Family.CHECKPOINTS: "ACCOUNTABLE",
            Family.CHAIN: "PROBABILISTIC",
        }[self.family]

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile_id": self.profile_id,
            "family": self.family.value,
            "card_id": self.card_id,
            "epoch_name": self.epoch_name,
            "decision_phase": self.phase,
            "membership_takes_effect": self.takes_effect if self.family is Family.LOG else None,
            "implementation": self.implementation,
            "fault_rule": self.fault_rule.value,
            "finality_kind": self.finality_kind,
            "quorum_rule": {
                Family.LOG: "MAJORITY",
                Family.VOTES: "STRICT_TWO_THIRDS" if self.two_thirds else "MAJORITY",
                Family.CHECKPOINTS: "AT_LEAST_TWO_THIRDS",
                Family.CHAIN: None,
            }[self.family],
        }


PROFILES: Mapping[str, Profile] = {
    profile.profile_id: profile
    for profile in (
        Profile("raft", Family.LOG, "raft", "term"),
        Profile("raft-joint", Family.LOG, "raft-joint", "term"),
        Profile(
            "etcd-raft",
            Family.LOG,
            "raft-joint",
            "term",
            takes_effect="APPLIED",
            implementation="impl.etcd-raft",
        ),
        Profile("paxos", Family.VOTES, "paxos", "ballot", phase="ACCEPT"),
        Profile("multi-paxos", Family.VOTES, "multi-paxos", "ballot", phase="ACCEPT"),
        Profile(
            "pbft",
            Family.VOTES,
            "pbft",
            "view",
            phase="COMMIT",
            two_thirds=True,
            fault_rule=FaultRule.BYZANTINE_MEMBERS,
        ),
        Profile(
            "tendermint",
            Family.VOTES,
            "tendermint",
            "round",
            phase="COMMIT",
            two_thirds=True,
            fault_rule=FaultRule.BYZANTINE_WEIGHT,
        ),
        Profile(
            "casper-ffg",
            Family.CHECKPOINTS,
            "casper-ffg",
            "epoch",
            phase="LINK",
            fault_rule=FaultRule.BYZANTINE_WEIGHT,
        ),
        Profile(
            "ethereum-phase0",
            Family.CHECKPOINTS,
            "ethereum-phase0",
            "epoch",
            phase="LINK",
            fault_rule=FaultRule.BYZANTINE_WEIGHT,
        ),
        Profile(
            "nakamoto-work",
            Family.CHAIN,
            "nakamoto-work",
            "height",
            fault_rule=FaultRule.INCLUSION_ONLY,
        ),
        Profile(
            "ouroboros", Family.CHAIN, "ouroboros", "slot", fault_rule=FaultRule.INCLUSION_ONLY
        ),
    )
}


def profile(profile_id: str) -> Profile:
    try:
        return PROFILES[profile_id]
    except KeyError:
        raise OcError(
            ConsensusReason.CONSENSUS_PROFILE_UNKNOWN, "no profile reads this protocol"
        ) from None


def guarantees(found: Catalog, chosen: Profile) -> list[dict[str, Any]]:
    """Published guarantees with their citations. They describe the mechanism only."""
    card = found.card(chosen.card_id)
    rows = []
    for name in ("safety", "progress", "finality"):
        facet = card.facets[name]
        codes = set() if facet.gap is None else {facet.gap}
        if facet.evidence != "PRIMARY":
            codes.add(ConsensusReason.CONSENSUS_GUARANTEE_WITHOUT_PRIMARY.value)
        rows.append(
            {
                "card_id": card.card_id,
                "card_version": card.card_version,
                "subject_version": card.subject_version,
                "facet": name,
                "evidence": facet.evidence,
                "reason_codes": sorted(codes),
                "statement": facet.to_dict(),
                "sources": [
                    {
                        "source": entry.source.to_dict(),
                        "role": entry.role,
                        "locator": citation.locator.to_dict(),
                    }
                    for citation in facet.citations
                    for entry in (found.sources.entries[citation.source_id],)
                ],
            }
        )
    return rows


def protocol_index(found: Catalog) -> list[dict[str, Any]]:
    """Every protocol and service card, and the profiles that can read a trace of it."""
    return [
        {
            "card_id": card.card_id,
            "name": card.name,
            "node_id": card.node_id,
            "card_version": card.card_version,
            "subject_version": card.subject_version,
            "profiles": sorted(
                item.profile_id for item in PROFILES.values() if item.card_id == card.card_id
            ),
            "gaps": [gap["facet"] for gap in card.gaps],
        }
        for card in found.cards.values()
        if card.node_id.startswith("agreement")
    ]


def compare_protocols(found: Catalog, left: str, right: str) -> dict[str, Any]:
    """Compare the published mechanisms alongside their trace profiles, when defined."""
    cards: dict[str, dict[str, Any]] = {}
    source_ids: set[str] = set()
    for side, requested in (("left", left), ("right", right)):
        chosen = PROFILES.get(requested)
        card = found.card(chosen.card_id if chosen else requested)
        if not (card.node_id == "agreement" or card.node_id.startswith("agreement.")):
            raise OcError(
                ConsensusReason.CONSENSUS_PROFILE_UNKNOWN,
                "the requested card is outside the consensus protocol catalog",
            )
        cards[side] = {
            "card_id": card.card_id,
            "card_version": card.card_version,
            "subject_version": card.subject_version,
            "trace_profile": chosen.to_dict() if chosen else None,
        }
        source_ids.update(c.source_id for facet in card.facets.values() for c in facet.citations)
    delta = compare(found, cards["left"]["card_id"], cards["right"]["card_id"])
    source_ids.update(c["source_id"] for row in delta["distinctions"] for c in row["citations"])
    return {
        "schema_version": "1.0",
        "catalog_digest": found.digest,
        "evidence_digest": found.sources.digest,
        "protocols": cards,
        "assumption_delta": delta,
        "sources": [found.sources.entries[key].source.to_dict() for key in sorted(source_ids)],
    }
