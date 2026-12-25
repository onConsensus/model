"""How to read a trace of each protocol, and the cards its guarantees come from."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from oc.consensus.reasons import ConsensusReason
from oc.core.errors import OcError
from oc.systems.catalog import Catalog


class Family(StrEnum):
    LOG = "LOG"  # a leader replicates indexed entries
    VOTES = "VOTES"  # a decision needs a quorum of votes in one epoch
    CHECKPOINTS = "CHECKPOINTS"  # links between checkpoints justify and finalize
    CHAIN = "CHAIN"  # blocks are included and may be removed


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
        Profile("pbft", Family.VOTES, "pbft", "view", phase="COMMIT", two_thirds=True),
        Profile("tendermint", Family.VOTES, "tendermint", "round", phase="COMMIT", two_thirds=True),
        Profile("casper-ffg", Family.CHECKPOINTS, "casper-ffg", "epoch", phase="LINK"),
        Profile("ethereum-phase0", Family.CHECKPOINTS, "ethereum-phase0", "epoch", phase="LINK"),
        Profile("nakamoto-work", Family.CHAIN, "nakamoto-work", "height"),
        Profile("ouroboros", Family.CHAIN, "ouroboros", "slot"),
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
                "facet": name,
                "evidence": facet.evidence,
                "reason_codes": sorted(codes),
                "statement": facet.to_dict(),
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
            "profiles": sorted(
                item.profile_id for item in PROFILES.values() if item.card_id == card.card_id
            ),
            "gaps": [gap["facet"] for gap in card.gaps],
        }
        for card in found.cards.values()
        if card.node_id.startswith("agreement")
    ]
