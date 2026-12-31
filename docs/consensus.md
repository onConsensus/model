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
| `compare` | Versioned cards, their assumption and cost differences, and trace profile rules |
| `analyze` | An annotated timeline with safety, progress and finality kept apart |
| `change` | Whether two member sets can decide separately, with the smallest witness |
| `convert` | A recorded result as a trace |

`analyze` exits with `4` when safety or finality is unresolved.

```bash
PYTHONPATH=src python -m oc consensus compare raft-joint etcd-raft
PYTHONPATH=src python -m oc consensus compare pbft hotstuff
```

The [comparison contract](../contracts/v1/consensus/comparison.schema.json)
carries the digests of the systems catalog and its evidence register. It
reports the published card versions and available replay profiles separately.
For example, the Raft and etcd Raft profiles recognize a configuration at
different points in the log. HotStuff has a catalog card and no replay
profile. The comparison reports gaps for unrecorded assumptions and costs.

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

## Fault bounds

The analyzer checks the declared model and maximum faults even when it observes
no contradictory votes. A crash-majority profile uses member counts and
requires the bound to leave a majority in each voting group. PBFT uses member
counts and requires fewer than one third to be faulty. Tendermint and the
checkpoint profiles apply that strict fault bound to voting weight. Unit
weights apply when no weights are supplied. Fault bounds and quorum thresholds
serve different purposes. For example, an FFG link accepts exactly two thirds
of the weight while its fault assumption remains strictly below one third.

The report keeps the positions of observed quorum evidence. A missing bound,
incompatible fault model, unsupported membership or out-of-range bound leaves
finality unresolved. For fixed-membership profiles, observations that change
the voter set or voting weights also leave finality unresolved. For log
profiles, the analyzer checks the declared bound against the recorded
configurations, including both groups during a joint configuration. These
checks apply the replay profiles' declared operating conditions. Verifying
conditions in a deployment requires separate deployment evidence.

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
  `UNRESOLVED`. Reports label log and voting finality as deterministic under
  their model, checkpoint finality as accountable, and chain confirmation as
  probabilistic. The chain reader does not estimate a confirmation probability.
- **Unresolved points** name the event, what is missing and what would settle
  it. A message without a recorded receipt may be lost, late or unrecorded.
- **Evidence** carries the trace digest and a digest for each event at its
  timeline position. Recorded events can also carry a JSON Pointer into the
  source file. Each catalog citation names the source revision, file digest
  and span digest. A guarantee that rests on an annotation carries
  `CONSENSUS_GUARANTEE_WITHOUT_PRIMARY`.
- **Conformance** is always `NOT_ASSESSED`.

Repeated votes count once. A member that votes for two values is listed as a
conflicting voter; if members may be Byzantine, its reports are then ignored.
Reporting a value as applied also reports it as committed. An entry copied from an earlier term is not committed by
counting copies.

## Recorded traces

The two adapters read `result.json` of the website experiments
`experiment-raft-handover-trace` and `experiment-ffg-finality`. They need a
local authorized public snapshot and a `SourceRef` whose digest matches the
file. For a Git revision, `convert` reads the exact local commit object.
Fixture revisions use a local directory. Neither file
records terms, votes or values, so the traces are `PARTIAL` and safety stays
`UNRESOLVED`. The repository holds an invented file with the same layout, not
the recordings.

The pinned validator-return result contains aggregate outcomes. The adapters
need event or observation rows and leave that result outside trace replay.
The private P02, E01 and A02 conformance references were unavailable.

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
