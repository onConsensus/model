# Replication

`oc.replication` compares a recorded attempt with the result it tried to repeat.
It says what kind of repetition it was, how far each number moved, and who should
look next. It runs no study, chooses no seed and confirms nothing.

## Commands

```bash
PYTHONPATH=src python -m oc replication compare tests/fixtures/synthetic/replication/source.json tests/fixtures/synthetic/replication/disagrees/request.json tests/fixtures/synthetic/replication/disagrees/attempt.json --authorization tests/fixtures/synthetic/replication/disagrees/authorization.json
```

```bash
PYTHONPATH=src python -m oc replication history tests/fixtures/synthetic/replication/source.json tests/fixtures/synthetic/replication/agrees/report.json tests/fixtures/synthetic/replication/disagrees/report.json --decisions tests/fixtures/synthetic/replication/decisions.json --as-of 2026-03-01T00:00:00Z
```

```bash
fixtures=tests/fixtures/synthetic/replication
PYTHONPATH=src python -m oc replication lineage "$fixtures/source.json" \
  "$fixtures/agrees/report.json" "$fixtures/disagrees/report.json" "$fixtures/incomplete/report.json"
```

Exit code `0` means the comparison is valid, whether or not the numbers agree.
`3` means it is refused, and `4` that something required is unknown.

## Records

| Record | Written | Holds |
|---|---|---|
| `request` | before the start | source digest, operator, data or seeds, cases, tolerances, compute limit |
| `authorization` | after the request, before the start | the owner's permission for that exact request |
| `attempt` | after the run | what was used, covered and measured; the source has the same form |
| `report` | by `compare` | label, differences, receipt lineage, limitations, next reviewer |

## Labels

The label follows from the receipts. An attempt that was planned as something
stronger than it earned is refused.

| Label | Needs |
|---|---|
| `SAME_SOURCE_REPLAY` | nothing new |
| `ALTERNATIVE_IMPLEMENTATION` | a program that does not contain the source's |
| `INDEPENDENT_RECOUNT` | the recorded output, counted by another person with a separate program and operator-controlled environment |
| `FRESH_REPEAT` | new inputs or seeds, but not everything below |
| `INDEPENDENT_REPLICATION` | another person, an environment the first operator does not control, and new inputs, or new seeds with a separate program |

Independence follows the person who is answerable. An agent, a CI job or a second
account shares the independence of its controller, and is never an independent
operator. Partly shared seeds or inputs are not new.
An independent environment must have a separate run ID and a controller distinct
from both the source environment controller and the source operator's identity
and controller. A new job on a host controlled by the original operator fails
that check, including when the original job ran on a shared cluster.

A study that covers every possible case has no fresh inputs or seeds. The most it
can get is an independent recount or an alternative implementation.

## From agreement to replication

| Standing | Means |
|---|---|
| `CONFIRMED_REPLICATION` | a person outside both runs confirmed this exact report |
| `AWAITING_CONFIRMATION` | it agrees and is independent; nobody confirmed it |
| `NOT_A_REPLICATION` | a valid comparison with a weaker label |
| `DISAGREEMENT` | a valid comparison that differs |
| `INCOMPLETE`, `INVALID` | cases are missing, or the comparison was refused |

Only `replication_confirmation` counts. Editorial acceptance, a release and a green
CI run change nothing. A history keeps every report beside the source. It also names
requests that never got a report, and does not average or outvote.

Use `history --review-ledger <file>` for the #6 ledger with assignments, conflicts,
and active decisions. `--decisions` reads a trusted snapshot of already assessed
decisions, such as the synthetic example. For either input a verifier's decision
must name the exact report digest, follow both run completions, and be in force at
the cutoff. Both operators, their controllers, and the two environment controllers are
excluded from confirmation.
Older reports without receipt lineage stay visible. To confirm one, compare its
original inputs again and submit the new report digest for review.

## Rules that are easy to miss

- **Tolerances.** The attempt and the authorization both name the request's digest.
  Editing a tolerance breaks those bindings. If either binding or the authorization
  fails, the report keeps the raw delta and leaves `within` unset.
- **Conclusions.** Opposite conclusions disagree, even within every tolerance.
  An omitted conclusion leaves the comparison undecided.
- **Identical results or raw output** from new inputs or seeds stay `UNKNOWN` until
  a person explains them. Recounting recorded output deliberately reuses those bytes.
- **Differences are shown** even when a comparison is refused.
- **History.** Future receipts stay outside the cutoff. Conflicting records for
  one attempt or run remain visible as invalid entries. Reused raw output
  across recorded fresh runs leaves their independence unresolved.

## Full example

`tests/fixtures/synthetic/replication-chain/` follows one invented study through
protocol, case ledger, accounting, manifest, assessment, edition, two attempts and
their history. The study stays `INCONCLUSIVE` although it is released and
replicated. `tests/replication/test_chain.py` changes one step at a time and checks
where it shows.

The lineage graph connects each comparison to its exact source and attempt
receipts, frozen request, authorization reference, result and evidence digests.
The synthetic chain links a #9 manifest and #15 assessments through the receipts.
It preserves both reported conclusions and the comparison outcome. A graph can
be complete while containing a refused or inconclusive comparison.

## Limits

- Receipts are trusted. Who controlled a machine, or whether a program was copied,
  cannot be checked here.
- Lineage records digest references from the supplied receipts. It neither fetches
  referenced objects nor authenticates signatures or assertions about their contents.
- Private replay receipts and the D01 and A07 references were unavailable. The
  checked-in receipts and review records are invented.
- Tolerances are not judged. A generous one makes agreement easy, so read it with
  the result.
- The label rules are a proposal until the owner confirms them.

## Claim-scoped evidence matrix

Generate the entirely synthetic example, then assess its archived records.

```bash
fixtures=/path/to/local/synthetic-replication
PYTHONPATH=tests:src python -m replication.assurance_cases "$fixtures"
PYTHONPATH=src python -m oc replication assess "$fixtures/source.json" \
  "$fixtures/request.json" "$fixtures/attempt.json" \
  --authorization "$fixtures/authorization.json" --protocol "$fixtures/protocol.json" \
  --ledger "$fixtures/ledger.json" --edition "$fixtures/edition.json" \
  --claim-graph "$fixtures/claim-graph.json" --assessments "$fixtures/assessments.json" \
  --as-of 2026-03-01T00:00:00Z
```

The example finds numerical agreement and carries forward both recorded
inconclusive conclusions. The report retains the original claim revision and
edition. It writes no claim graph edge. A definitive disagreement is shown as
`DISPUTED` beside both values and the frozen tolerance. Missing cases keep
their own counts and prevent a claim-level interpretation. A corroborating
comparison with an active, exact verifier receipt shows that the decision was
recorded. It confers no authority over the claim revision or its publication.

### Preregister exact controls

Before an attempt, record the comparison protocol using the versioned
`replication/protocol` contract. Bind the source receipt digest, exact claim
revision, optional edition digest, case ledger, method identities, implementation
and environment revisions, exclusions, and tolerances. Put the protocol digest
in the request. The recorded human authorization and attempt must both name
that exact request. When a protocol is supplied, changes to the protocol,
tolerances, or required versions block the tolerance verdict while keeping the
raw deltas. The dossier uses the original timestamps and needs the
authorization recorded before execution. Authenticated timestamp custody and
the scientific adequacy of the design remain human responsibilities.

Both receipts can record versioned provenance, including method digests,
implementation and environment revisions, and dependency digests. Common
runtime or library dependencies remain visible. Common analysis, oracle,
generator, data collection or infrastructure can compromise independence.
An independent recount intentionally uses recorded outputs and needs separate
analysis and control of the environment. The comparison reports cross-role
output reuse even if the datum moved to another receipt field. It keeps
actual freshness and dependency classification pending human verification
of the source records.

The matrix joins the exact claim and source experiment through the existing
claim graph, checks the frozen methodology ledger, and checks edition
lineage against the edition-selected run. A superseded or withdrawn edition,
a changed claim revision, or a recorded claim alert prevents a new affirmative
interpretation from that scope. If supplied, paired statistical assessments
must match receipt evidence digests, method, measured value and conclusion.
Intervals are carried as recorded. The comparer computes no probability of
replication and performs no equivalence test.

### Human decisions and follow-up scope

The owner needs to ratify when fresh inputs with the original implementation
are sufficient and which shared dependencies invalidate independence.
An independent programme also needs an external custodian for the original
records and protocol timestamp, attestations about shared code, data,
institutions and infrastructure, source-rights decisions, and distinct
scientific and editorial decision owners. A follow-up to #25 can specify and
test authenticated custody and dependency attestations once those roles are
assigned. The existing private Drive records were unavailable for this
implementation.
