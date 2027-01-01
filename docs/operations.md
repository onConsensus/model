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
  --policy-revision "$policy_digest" --index-revision "$index_revision" \
  --model-revision "$model_revision" --events "$event_log"
```

Health reads the persisted snapshot without updating either file. It returns
`READY` with exit 0 when the active generation and expected revisions are
consistent and service has no stop or pending rollback. A missing, stale,
corrupt or interrupted snapshot returns `NO_DECISION` with exit 4. The
report includes only digests, counts and codes. It measures stored control
state. Model, index and log arguments are optional checks. With a log,
health reports counts of open reservations with or without matching telemetry,
route conflicts, unreserved deliveries, and settled attempts whose event is
absent from the retained log. That last count can reflect ordinary retention.
Health leaves settlement and incident decisions to the operator. Accounting
reads the control and log snapshots separately, so stop dispatch first when
performing incident reconciliation.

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

Normally use one controller per deployment directory. File locks and snapshot
version checks reject overlapping writers using the same protected directory.
A stale controller refuses new serving checks and writes until reopened.
Threaded callers share the controller's checks and state transition lock.
Before dispatch, call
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

Optional `max_open_attempts` and `max_reserved_memory_bytes` bound concurrent
reservations. When the total memory limit is configured, every outstanding
attempt needs a memory bound. With `require_route_binding`, pass `revisions`
and `sources` to `reserve`. Revisions are the event's policy, index, model and
source-set digests. The source set is checked for current withdrawal before
reservation. A completion must match the persisted binding even if later
work runs against a new generation. A mismatched completion leaves the
reservation open for reconciliation.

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

The writer holds an exclusive local directory lock, compares the version of
both files and atomically replaces each file. Health and state loads use a
shared lock. The controller reads the on-disk version for each new serving
check. This checks freshness at the gate. The dispatcher must still stop or
cancel work already admitted when a withdrawal arrives.

The writer saves
`restrictions.json` first, with revocations, quarantine holds, stops, a control
digest and a checkpoint covering reservations, charges, policy and the failure
counter. Reopening the controller finishes a pending rollback and reapplies
restrictions and committed accounting. A restored control copy outside the
recorded predecessor opens a stop. A restrictions file older than control is
refused. Re-exporting the same artifact with a changed manifest carries forward
the quarantine or withdrawal. Recovery of an older control snapshot reapplies
recorded holds by artifact identity, including where the restored file knows
the artifact by a different manifest. A revoked source stays blocked in new generations.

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

- Keep both control files in one protected local directory on a filesystem
  with POSIX advisory locks, atomic rename, and durable file and directory
  synchronization. The design covers cooperating workers and interrupted
  transitions. Coordinated restoration of both files and physical crash
  behavior on other filesystems remain outside verification. If the first
  initialization leaves only one file, health refuses the incomplete snapshot.
  Recover it from a trusted source before restarting. A disk failure before
  any restrictions write latches only the process that observed it. Stop
  dispatch through the operator's control before restoring service.
- The append-only control journal and attempt keys remain for operational
  safety. The telemetry retention period governs the event log. Private
  backups, correlation risk from task digests and cleanup of control history
  need deployment-specific handling.
- Independent retention review, production review decisions and end-to-end
  dispatcher and cache integration are pending. The private Drive references
  in #27 were unavailable. The website rollback and CI rehearsal references
  came from the issue's pinned revision. The local controller restores model
  and index state.


## Log maintenance and performance diagnostics

```bash
PYTHONPATH=src python -m oc operations-maintain "$event_log"
PYTHONPATH=src python -m oc operations-maintain "$event_log" --apply
```

The first command reports the planned byte counts and redundant deliveries.
The second atomically rewrites a compact, canonical log. Compaction holds
the same directory lock as append and expiration, and retains amendment
results and loss markers. A torn tail needs an explicit `--as-of` before
recovery. To apply the configured retention policy, pass
`--expire-with "$limits_file" --as-of "$utc_cutoff" --apply`. A malformed
complete line refuses maintenance. A retained loss marker produces exit 4,
even when compaction succeeded. A missing log must be reconciled before
running health with `--events`.

`max_report_bytes` bounds log input to the standard summary and health
accounting paths. Use maintenance to inspect or compact larger existing
logs in a controlled local session. `max_p95_duration_ms` adds a diagnostic
with the observed p95, the threshold and measured and total attempts.
Degraded performance and unknown measurements return exit 4 from
`operations`. The existing p95 rule requires at least 20 measurements.
This is a report over the supplied log window. Select and retain that window
under the reviewed local policy.

## Scalability rehearsal

```bash
PYTHONPATH=src:tests python -m operations.scalability --sizes 8 32 128 \
  --repeats 5 --profile --temp-root /path/to/private/scratch
```

Use a private scratch root outside Git for the synthetic SQLite fixture.
The harness generates fixed Git snapshots, lexical sources, graphs, task
bundles and telemetry. It excludes setup and independently captures median wall
and CPU time, peak Python allocations, stored fixture bytes and the output
digest. CPU includes completed Git subprocesses. Python allocation peaks
exclude native SQLite and subprocess memory. The claim task fixture is reused
at every size. The retrieval workload measures one successful query over
the stated corpus size. The other sizes count pages, evidence links, task
replays or telemetry events respectively.

At 128 units on the local Python 3.12.14 Linux x86-64 environment, output
digests matched across the baseline and follow-up for all 15 workload and
size pairs.

| Workload | Baseline wall ms | Follow-up wall ms | Follow-up CPU ms | Peak Python bytes | Stored fixture bytes |
|---|---:|---:|---:|---:|---:|
| Site indexing | 52.623 | 53.700 | 55.107 | 682,275 | 53,515 |
| Lexical retrieval | 260.499 | 297.089 | 297.097 | 870,845 | 466,944 |
| Claim graph | 46.727 | 50.489 | 50.500 | 302,032 | 154,194 |
| Claim orchestration | 346.040 | 335.906 | 335.912 | 33,596,758 | 3,182 |
| Telemetry summary | 54.652 | 31.223 | 31.230 | 509,708 | 111,488 |

The telemetry path now validates local events once and groups families in a
single pass. Peak Python allocations dropped from 963,574 bytes at 128
events. The non-telemetry rows are reference measurements for code outside
this change.

1. Audit fixed-size reads and repeated schema and policy validation in
   claim orchestration. The tiny repeated bundle produced a roughly
   32 MiB Python allocation peak. Coordinate any bounded read change with
   the core maintainer and recheck all byte and rights boundaries.
2. Profile exact rights and provenance checks in lexical retrieval before
   optimizing SQLite ranking. Test reusable decisions only with identical
   policy, source, purpose, audience and cutoff. Coordinate with the
   retrieval owner and its existing scientific retrieval work.
3. For sustained telemetry writes, compare local indexed attempt admission
   with the existing JSONL scan and crash markers. Preserve exact replay,
   amendment ordering and retention semantics. The implemented optimization
   addresses reporting.
4. Measure batched Git process overhead for the index and reuse verified
   immutable graph snapshots where the digest and cutoff agree. The current
   profiles mainly show Git waiting and Python schema processing.
5. Consider a Rust candidate only after profiling a stable CPU-bound pass
   in isolation and comparing bit-for-bit output, fail-closed behavior,
   dependency costs and equal workload throughput against optimized Python.
   The observed profiles give priority to fewer reads, checks and process
   calls in Python. No matched Rust measurements were made.
