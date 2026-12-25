# Claims

`oc.claims` records atomic statements, the evidence for and against them, and
how both change. A trace says what is known at one time. It does not say that a
claim is true.

```bash
PYTHONPATH=src python -m oc claim one-leader-rate tests/fixtures/synthetic/claims/disputed --as-of 2026-01-15T12:00:00Z
```

Exit codes: `0` every check passed, `4` `NO_DECISION`.

#7 asks for `oc trace claim`. The index area registers `oc trace`, and one name
cannot have two owners, so this is `oc claim` until the areas agree. The handler
is public (`configure_trace`, `run_trace`) and a shared command can call it.

## The graph

The graph is an append-only log with linked digests, like the
[review ledger](review.md). Its nodes never change.

| Entry | Meaning |
|---|---|
| `claim` | One revision of one statement: typed subject, predicate, object, unit, denominator, population, setting, assumptions, uncertainty, sources and validity |
| `evidence` | One result of one run in one package, with its controls and finding |
| `edge` | `supports`, `contradicts`, `disputes`, `derived_from`, `reproduces` or `supersedes`. Read it as "source relation target" |
| `status` | Opens a dispute, settles one, or retracts |
| `publication` | That readers can see a claim |

A correction is a new revision that names the one before. Circular derivation is
refused by claim ID, so a new revision cannot hide it.

## States and outcome

These are separate and none is derived from another:

| State | Values |
|---|---|
| Evidence | `PROPOSED`, `SOURCED`, `SUPPORTED`, `REPRODUCED` |
| Review | `UNREVIEWED`, `REVIEWED` (a `scientific_review` receipt) |
| Approval | `NONE`, `SOLE_OWNER`, `EDITOR` (editorial receipts) |
| Publication | `UNPUBLISHED`, `PUBLISHED`, `WITHDRAWN` |
| Dispute | `NONE`, `DISPUTED`, `RETRACTED` |

The outcome is `supported`, `insufficient_evidence`, `disputed` or `retracted`.
Only `supported` gives `ANSWERED`, and it needs all ten checks: schema, joins,
identity, authority, rights, time, math, experiment, replication and review.

- **UNKNOWN** means something is absent, such as a review. **FAIL** means a check
  found a fault. Neither passes.
- **Schema** and **identity** are settled when the graph is loaded: a fault there
  refuses the whole graph. They pass in every trace.
- **Editorial approval, publication and signatures** are shown, but no check reads them.

## Rules that are easy to miss

- **Numbers** are compared exactly, at the precision the claim is stated with.
  Units are never converted: a conversion is a derived claim.
- **Setting and population** must match. A simulation cannot support a claim about
  the field, directly or through a derived claim.
- **Two packages with one result digest** stay two items marked `same_result_as`.
  A reproduction also needs another operator, run and package, the same setting and
  population, and a `replication_confirmation` receipt.
- **Counter-evidence** disputes a claim until an editor settles it. A failed
  replication, a failed control or a retracted source stays visible.
  Withdrawing the counter-evidence does not settle anything.
- **Doubt is cheap, certainty is not.** Anyone can record a dispute. Settling and
  retracting need a human receipt for that exact revision. An unconfirmed
  retraction counts as a dispute.
- **Derived claims** need every ancestor to be current, undisputed and supported.
- **Hidden evidence:** if the policy withholds an item, the trace says
  `withheld: true` with a rights code, and names nothing. A hidden contradiction
  still disputes the claim.
- **As of:** a query for an earlier time ignores everything recorded later, and
  gives the same bytes as it did then, under the same rights policy.

## For other areas

- `RecordedClaims` implements core's `ClaimStore`. `active` there means neither
  disputed nor withdrawn, and nothing more.
- `ClaimGraph.contradicting_sources` lets [retrieval](retrieval.md) show
  counter-evidence beside a result.

## Limits

- All claims, runs and people in the fixtures are invented. No website study has
  been entered.
- The graph checks what was recorded. It does not run an experiment, read the cited
  lines or judge whether an uncertainty method fits (#15, #21, #25).
- Two entries with the same second are ordered by position, but an `as_of` query
  cannot separate them.
