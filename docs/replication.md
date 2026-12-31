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
| `INDEPENDENT_RECOUNT` | the recorded output, counted by another person with a separate program |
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
the cutoff. Both operators and their controllers are excluded from confirmation.
Older reports without receipt lineage stay visible. To confirm one, compare its
original inputs again and submit the new report digest for review.

## Rules that are easy to miss

- **Tolerances.** The attempt and the authorization both name the request's digest.
  Editing a tolerance breaks those bindings. If either binding or the authorization
  fails, the report keeps the raw delta and leaves `within` unset.
- **Conclusions.** Opposite conclusions disagree, even within every tolerance.
- **Identical results or raw output** from new inputs or seeds stay `UNKNOWN` until
  a person explains them. Recounting recorded output deliberately reuses those bytes.
- **Differences are shown** even when a comparison is refused.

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
