# Consensus

`oc.consensus` reads one consensus trace and says what it shows (#18). It
replays recorded or synthetic events offline. It never runs a protocol.

## Run it

```bash
PYTHONPATH=src python -m oc consensus analyze tests/fixtures/synthetic/consensus/raft-prior-term.json
```

```bash
PYTHONPATH=src python -m oc consensus change a,b,c a,b,c,d,e
```

| Action | Answers |
|---|---|
| `profiles` | Which protocols are catalogued and which traces can be read |
| `analyze` | An annotated timeline with safety, progress and finality kept apart |
| `change` | Whether two member sets can decide separately, with the smallest witness |
| `convert` | A recorded result as a trace |

`analyze` exits with `4` when safety is unresolved.

## A trace

A trace names its profile, its provenance and its model: fault model, fault
bound, timing and first voting members. Any of these may be `null`, which means
unknown. `recording` says whether the recorder claims that nothing is missing.

A **profile** says how to read the events: what the epoch is called (term,
ballot, view, round), which votes decide, and when a membership change takes
effect. `raft` applies the published rule (when stored) and `etcd-raft` the rule
that library documents (when applied).

| Family | Profiles | A decision needs |
|---|---|---|
| Log | `raft`, `raft-joint`, `etcd-raft` | Copies on a majority, in the leader's own term |
| Votes | `paxos`, `multi-paxos`, `pbft`, `tendermint` | A quorum of votes in one epoch |
| Checkpoints | `casper-ffg`, `ethereum-phase0` | Links with two thirds of the weight |
| Chain | `nakamoto-work`, `ouroboros` | Nothing is final here; only inclusion is reported |

## Reading the result

- **Safety.** `VIOLATION_WITNESSED` needs two incompatible events and lists
  them. `DISAGREEMENT_OUTSIDE_MODEL` means that the recorded contradictions
  already break the stated fault assumption. `NO_VIOLATION_OBSERVED` covers this
  trace only.
- **Progress.** `OBSERVED` means that the events account for a decision and
  `REPORTED` that a member says so. `liveness` is always `NOT_ESTABLISHED`: a
  finite trace cannot show that something eventually happens.
- **A stopped trace** is a lack of progress. It is never a safety violation.
- **Finality.** Inclusion in a block gives `INCLUDED_ONLY`. If the finality rule
  was met but the fault model is missing, broken or contradicted, the state is
  `UNRESOLVED`.
- **Unresolved points** name the event, what is missing and what would settle
  it. A message without a recorded receipt may be lost, late or unrecorded.
- **Guarantees** come from the systems catalog with their locators. One that
  rests on an annotation carries `CONSENSUS_GUARANTEE_WITHOUT_PRIMARY`.
- **Conformance** is always `NOT_ASSESSED`.

Repeated votes count once. A member that votes for two values is listed as a
conflicting voter; if members may be Byzantine, its reports are then ignored.
Reporting a value as applied also reports it as committed. An entry copied from an earlier term is not committed by
counting copies.

## Recorded traces

The two adapters read `result.json` of the website experiments
`experiment-raft-handover-trace` and `experiment-ffg-finality`. They need a
local checkout and a `SourceRef` whose digest matches the file. Neither file
records terms, votes or values, so the traces are `PARTIAL` and safety stays
`UNRESOLVED`. The repository holds an invented file with the same layout, not
the recordings.

## Limits

- Any other report by a member is taken at its word, even if a Byzantine member
  could have invented it.
- A committed entry that is later overwritten, a change of several voters at once
  under `raft`, a commit without a recorded election, and two different
  checkpoints at epoch 0 are not flagged.
- Two finalized checkpoints conflict here only if they share an epoch. Ancestry
  is not modelled.
- Vote traces have one fixed member set. Log traces support changes.
- There are no trace profiles for Viewstamped Replication, Zab, HotStuff, DAG or
  leaderless protocols. Their cards are catalogued, with gaps.
- A crash and a late message look the same in a trace. The analysis does not
  guess.
