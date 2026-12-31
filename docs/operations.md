# Operations

`oc.operations` records local attempts, summarizes observed quality and usage,
and controls serving with exact revisions. All examples use synthetic data.
[Issue #27](https://github.com/onConsensus/model/issues/27)

## Reports

```bash
PYTHONPATH=src python -m oc operations tests/fixtures/synthetic/operations/week/events.jsonl \
  --limits tests/fixtures/synthetic/operations/week/limits.json
```

The report shows task outcomes and attempt outcomes separately, including failed
and cancelled attempts and retries. Latency uses the p50 and p95 of available
measurements. Resource use includes model calls, tokens, peak memory, energy and
reviewer time with explicit missing counts where applicable. Use
`--markdown <file>` for a readable summary. [Synthetic report](../tests/fixtures/synthetic/operations/week/summary.md)

```bash
PYTHONPATH=src python -m oc operations-health "$state_dir" --limits "$limits_file" \
  --policy-revision "$policy_digest" --index-revision "$index_revision"
```

Health reads the persisted snapshot without updating either file. It returns
`READY` with exit 0 when the active generation and expected revisions are
consistent and service has no stop or pending rollback. A missing, stale,
corrupt or interrupted snapshot returns `NO_DECISION` with exit 4. The
report includes only digests, counts and codes. It measures stored control
state. Use the live controller for request-level authorization and serving
checks.

## Telemetry and retention

Each attempt event carries a task digest, attempt number, task family, UTC day,
fixed outcome codes, exact model, index and policy revisions, and optional
usage and quality measurements. The event schema refuses free-text fields.
Read and write errors for malformed entries omit offending values and member
names. Use `event_for` with the full #19 route document and a matching core
receipt. Omit the receipt on a crash to record `FAILED`. The router's
`route_event` is a routing summary with a separate contract.

Identical deliveries are counted once. A later event may add review findings
to an attempt. A conflict with its previous measurements or task family is
refused before the log changes. Treat event producers as trusted collectors
and supply actual verified digests. Shape validation alone cannot authenticate
a claimed review, reproduction authorization or accepted change.

Costs count all observed attempts, including failed retries. An accepted-change
cost uses all attempts for tasks with a recorded engineering change.
`null` represents unknown cost or an empty denominator. Costs remain unknown
if the report detects a missing attempt or cut-off record. On incomplete
reports, rates describe the observed portion only. Assertions, citations,
false assurance, reproduction, reviewer corrections, accepted changes, builds,
regressions and escaped critical defects have explicit denominators.

Call `EventLog.expire(limits["retention_days"], as_of)` with a validated local
limits document. Retention uses UTC day boundaries and keeps the cutoff day.
It preserves a marker for a cut-off record while that record could be in the
window. If retention removes earlier attempts for a retry still in the window,
the report conservatively treats that history as incomplete. A supplied
`retention_review_digest` references the review for the operator to check.
Telemetry files created or rewritten by this package are owner-readable and
owner-writable.

## Serving and budgets

Use one writer per deployment directory. Before dispatch, call
`Controller.require_route` with the policy, index and any model revision the
caller intends to use and the digests of the relevant sources. Call `reserve`
with cost and token upper bounds before starting an attempt. The policy checks
in `check_outbound` also apply before sending content to a local consumer.
Routes, retrieval consumers and cache readers must use these gates before
serving content. Keep generation manifests complete and verify artifact
identity and checks at admission through trusted callers.

| Condition | Controller behavior |
|---|---|
| Reservation exceeds limits | Refuse that attempt |
| Unknown measured cost, measured overrun or repeated failure | Open a stop |
| Configured duration or peak-memory ceiling | Require a reservation bound and stop on missing or excessive measurements |
| Kill switch | Open a stop |
| Generation quarantined or withdrawn | Select the last activated generation of the same kind that still passes the policy and withdrawal checks |
| No permitted fallback | Open a stop |

The worker must enforce time and memory limits during execution. The
controller checks reservations and measured completion. Settle each
reservation with its attempt event, including failures and cancellations.
An attempt finishing on a later UTC day consumes that day's budget. Open
reservations carry forward until settled. A late report for an earlier day is
charged conservatively to the current budget day.

Activation, reinstatement, policy change and restart consume scoped decisions
from the #6 `ReviewRegistry`. Reinstatement refers to the exact quarantine,
and an eligible reinstated generation requires explicit activation before
serving again. A restart refers to a specific stop digest. The main-branch
review ledger still lacks the four operations decision types, so production
approval is pending the shared review-contract change. Synthetic tests inject
a registry with scoped fixtures.

## Recovery and incidents

The writer atomically replaces each file in the control directory. It writes
`restrictions.json` first, with revocations, quarantine holds, stops, a control
digest and a checkpoint covering reservations, charges, policy and the failure
counter. Reopening the controller finishes a pending rollback and reapplies
restrictions and committed accounting. A restored control copy outside the
recorded predecessor opens a stop. A restrictions file older than control is
refused. Re-exporting the same artifact with a changed manifest carries forward
the quarantine or withdrawal. A revoked source stays blocked in new generations.

For an incident, `Controller.contain` applies containment and returns a
receipt bound to sanitized attempt digests and the before and after state.
`replay_incident` rebuilds that receipt from the same inputs. An incident
remains open for human review. The classification table consumes the #10
evaluation violation codes. Unknown event origins stop serving.

For recovery, first stop dispatch, keep the current restrictions file and
reopen the controller with the current configured policy and limits. Inspect
`operations-health` and reconcile pending attempts from authorized local
receipts. Obtain a #6 restart decision for each open stop before resuming.
If a disk write itself failed, the process latches closed and the operator
must verify persistence and repeat the containment request after fixing the
disk. The recovery tests interrupt writes at each step of a rollback and
verify withdrawn content stays blocked.

## Evidence and limits

```bash
PYTHONPATH=src python -m unittest discover -s tests/operations -t tests
PYTHONPATH=src:tests python -m operations.benchmark --repeats 25
```

The benchmark times parsing and summarizing the committed synthetic week and
checks the expected summary on every repetition. Durations inside that fixture
are invented. Neither the fixture nor the benchmark measures production
inference, scientific reliability, actual cost or site rollback.

- Keep both control files in a private local directory. Concurrent writers,
  coordinated restoration of both files, and a writer with access to the
  entire directory are outside the recovery guarantees. State and log
  updates use separate files. An interrupted orchestration flow may require
  the operator to reconcile a reservation and its telemetry.
- The append-only control journal and attempt keys remain for operational
  safety. The telemetry retention period governs the event log. Private
  backups, correlation risk from task digests and cleanup of control history
  need deployment-specific handling.
- Independent retention review, production review decisions and end-to-end
  dispatcher and cache integration are pending. The private Drive references
  in #27 were unavailable. The website rollback and CI rehearsal references
  came from the issue's pinned revision. The local controller restores model
  and index state.
