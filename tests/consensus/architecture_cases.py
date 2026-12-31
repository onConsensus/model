"""Public synthetic committee observations and scientific reasoning cases."""

from oc.consensus.committees import MODEL, handoff_subject
from oc.consensus.intersections import Committee, Threshold
from oc.core.canonical import digest_bytes, pretty

OLD = Committee("old", {"a": 4, "b": 3, "c": 2, "d": 1}, Threshold.STRICT_TWO_THIRDS, 3)
NEW = Committee("new", {"b": 2, "c": 4, "e": 3, "f": 1}, Threshold.STRICT_TWO_THIRDS, 3)
RED = digest_bytes(b"synthetic red")
BLUE = digest_bytes(b"synthetic blue")


def certificate(event_id, epoch, committee, signers, purpose, subject, **fields):
    return {
        "event_id": event_id,
        "kind": "certificate",
        "epoch": epoch,
        "committee_id": committee,
        "signers": list(signers),
        "purpose": purpose,
        "subject_digest": subject,
        **fields,
    }


def handoff(
    name="weighted-handoff", *, new_signers="ce", recording="COMPLETE", before=(), after=()
):
    digest = handoff_subject(name, 0, OLD, NEW)
    events = [
        *before,
        certificate("handoff-old", 0, "old", "ab", "HANDOFF_OLD", digest),
        certificate("handoff-new", 1, "new", new_signers, "HANDOFF_NEW", digest),
        {
            "event_id": "activate-new",
            "kind": "handoff",
            "epoch": 1,
            "committee_id": "new",
            "old_certificate": "handoff-old",
            "new_certificate": "handoff-new",
        },
        *after,
    ]
    return {
        "schema_version": "1.0",
        "trace_id": name,
        "model_revision": MODEL,
        "recording": recording,
        "initial": {"epoch": 0, "committee_id": "old"},
        "committees": [OLD.to_dict(), NEW.to_dict()],
        "events": [{"tick": tick} | event for tick, event in enumerate(events)],
    }


EXERCISES = (
    {
        "case_id": "messages-versus-authenticators",
        "left": "pbft@paper1999",
        "right": "hotstuff@podc2019",
        "path": ["cost_comparison", "state"],
        "expected": "INCOMPARABLE_SCOPE",
        "rationale": (
            "A per-exchange replica message count is a different "
            "quantity from authenticators per successful view."
        ),
    },
    {
        "case_id": "monolithic-versus-modular",
        "left": "nakamoto-work@bitcoin-design-v1",
        "right": "op-stack@spec-a372bef",
        "path": ["right", "layers", "settlement", "state"],
        "expected": "DOCUMENTED",
        "rationale": (
            "The rollup profile documents settlement on L1 separately "
            "from sequenced transaction inclusion."
        ),
    },
    {
        "case_id": "sampling-is-not-settlement",
        "left": "op-stack@spec-a372bef",
        "right": "celestia-da@node-fc496fd",
        "path": ["right", "layers", "settlement", "state"],
        "expected": "UNKNOWN",
        "rationale": (
            "A sampling-based availability component supplies no application settlement rule."
        ),
    },
    {
        "case_id": "finality-kind-is-not-a-family",
        "left": "ouroboros@crypto2017",
        "right": "casper-ffg@paper-registered-v1",
        "path": ["right", "finality"],
        "expected": "ACCOUNTABLE",
        "rationale": (
            "A stake-weighted checkpoint gadget and a "
            "selection-by-stake chain have distinct finality models."
        ),
    },
    {
        "case_id": "dag-is-not-a-finality-model",
        "left": "sailfish@tla-registered-v1",
        "right": "narwhal-tusk@reference-727530c",
        "path": ["right", "finality"],
        "expected": "UNRESOLVED",
        "rationale": (
            "The data structure and dissemination component alone do "
            "not define a finalization condition."
        ),
    },
    {
        "case_id": "ibc-inherits-remote-trust",
        "left": "tendermint@registered-v1",
        "right": "ibc-client@ics002-88ffc05",
        "path": ["right", "finality"],
        "expected": "INHERITED",
        "rationale": (
            "The exact IBC client and trusted state determine how remote commitments are verified."
        ),
    },
)


def files():
    runs = {
        "weighted-handoff": handoff(),
        "weighted-shortfall": handoff("weighted-shortfall", new_signers="bef"),
        "incomplete-handoff": handoff(
            "incomplete-handoff",
            recording="PARTIAL",
            after=({"event_id": "missing", "kind": "gap"},),
        ),
        "conflicting-decisions": handoff(
            "conflicting-decisions",
            before=(certificate("prior", 0, "old", "ab", "DECISION", RED, slot=2),),
            after=(certificate("later", 1, "new", "ce", "DECISION", BLUE, slot=2),),
        ),
        "architecture-exercises": {"schema_version": "1.0", "cases": list(EXERCISES)},
    }
    return {
        f"architecture/{name}.json": pretty(document).encode() for name, document in runs.items()
    }
