# Operations

`oc.operations` records what each attempt cost and achieved, and decides whether
anything may serve. It works on local files and deploys nothing.
Refers to [#27](https://github.com/onConsensus/model/issues/27).

**No real task has been measured.** The committed event log is invented.

## Try it

```bash
PYTHONPATH=src python -m oc operations tests/fixtures/synthetic/operations/week/events.jsonl --limits tests/fixtures/synthetic/operations/week/limits.json
```

[summary.md](../tests/fixtures/synthetic/operations/week/summary.md) is the same
summary as a readable page. `--markdown <file>` writes one.

## Telemetry

One event is one attempt. It has no free-text member: every string is a digest,
a day or one of a fixed set, and unknown members are refused. So a prompt, an
identifier or a key has no place to go. The refusal does not quote the value.

- A crashed attempt is an event too, with outcome `FAILED`.
- `null` means unknown. An unknown cost is never written as 0.
- An answer is `UNVERIFIED` until an event names a person's review record. A
  review may be added to an event later; a measurement cannot be changed.
- A repeated delivery is counted once. Two different events for one attempt are
  an error.

## Measures

Costs divide the cost of **every** attempt by the tasks a person verified, or by
the changes a person accepted. Every change counts, also if a later attempt at
the task ended without one. There is no cost per task without a verified
task, with an unknown cost or with a missing attempt; `reason_code` says which.

Rates have explicit denominators. What nobody checked is counted under
`not_checked` and never as good. Reproduction counts only runs that someone
authorized and that took place.

## Control

| Rule | Effect |
|---|---|
| Budget | An attempt needs a reservation that fits the daily and single limits |
| Overflow or unknown cost | Serving stops |
| Repeated failures | Serving stops |
| Kill switch | Serving stops |
| A change that cannot be saved | Serving stops in this process |
| Failed or missing check | The generation is quarantined and cannot be reinstated |
| Quarantine or revocation | Rollback to the last generation a person activated that may still serve |
| No generation left | Serving stops |

The machine may stop, quarantine and roll back. A person has to activate a
generation, lift a quarantine, change the policy or restart after a stop. Each
decision comes from the review registry (#6) and names a digest of exactly that
stop or quarantine, so an old decision does not cover a new event.

## Recovery

Revocations, quarantines and open stops are in their own file, which is written
first.

| What happened | Result on the next start |
|---|---|
| Crash during a rollback | The rollback is finished |
| `control.json` replaced by an older copy | Restrictions and open stops still apply, and serving stops |
| `control.json` replaced by the copy before the last change | Restrictions and open stops still apply. It looks like an interrupted write |
| Event log cut off | The loss stays marked until the lost event would have expired |
| One of the two files is missing | Refused |

Tests stop the program before every file write of a rollback and check these.

A revoked source stays blocked for good, also in a generation built later. A
generation made under another policy is stale and is never a fallback.

## Incidents

`oc.operations.incidents` lists twelve classes with severity and containment.
`Controller.contain` applies the containment and returns a record of digests and
codes that can be rebuilt from its inputs. A record always says
`"resolved": false`: closing an incident is a person's decision. If the class,
an event or the origin of an event is unknown, everything stops.

`check_outbound` refuses a payload with planted secret text, a revoked source or
a transfer the policy does not allow.

## Limits and open decisions

- Whoever can write both state files can remove restrictions. They are not
  signed. Two old copies restored together are not noticed.
- An interrupted write can lose the last reservation, but no restriction or stop.
- If the disk is full, a stop lives only in the running process. Whoever calls
  gets an error and has to repeat the request before restarting the program.
- A reservation left by a crash holds budget until a `FAILED` event settles it.
- State is one small file per deployment, for one process. It is not a database.
- Attempts are remembered for good, so the state file grows with every task.
- The review ledger (#6) does not know the four decision types of this area yet.
  Until it does, nothing can be activated or restarted.
- `route_event` of the router has another shape than an attempt event. Use
  `event_for`, which takes the route document.
- **Owner decision:** the retention period. The fixture uses 30 days and the
  summary shows that no independent review of it exists.
