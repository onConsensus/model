# Claims

`oc.claims` records atomic statements, the evidence for and against them, and
how both change. A trace says what is known at one time. It does not say that a
claim is true.

```bash
PYTHONPATH=src python -m oc claim one-leader-rate tests/fixtures/synthetic/claims/disputed --as-of 2026-01-15T12:00:00Z
```

Exit code `0` means the recorded evidence passed every required software
check. Exit code `4` means `NO_DECISION`. The CLI uses the local bundle's
`graph.json`, `policy.json` and `reviews.json`. If policy or review records
are absent, the affected checks remain unknown.

#7 asks for `oc trace claim`. The index area registers `oc trace`, and one name
cannot have two owners, so this is `oc claim` until the areas agree. The handler
is public (`configure_trace`, `run_trace`) and a shared command can call it.

For historical reconstruction, set `--as-of` to the earlier time and optionally
supply `--claim-revision` with that exact revision digest. An obsolete revision
queried after its successor is marked superseded. `--graph-head` checks the
loaded log against an independently recorded head. `--policy-revision` checks
the rights policy digest.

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

A correction is a new revision that names the one before. Circular derivation
is refused by claim ID. The local reader indexes revisions, inbound and
outbound edges, statuses and publication events by their exact record IDs.
Its in-memory graph is immutable. Pin the graph head when verifying history
against an independently trusted record.

## States and outcome

These are separate and none is derived from another:

| State | Values |
|---|---|
| Evidence | `PROPOSED`, `SOURCED`, `SUPPORTED`, `REPRODUCED` |
| Review | `UNREVIEWED`, `REVIEWED` (a `scientific_review` receipt) |
| Approval | `NONE`, `SOLE_OWNER`, `EDITOR` (editorial receipts) |
| Publication | `UNPUBLISHED`, `PUBLISHED`, `WITHDRAWN`, `UNVERIFIED` |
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
  population, an independently identified source of kind `evidence_package`
  or `dataset`, and a `replication_confirmation` receipt.
- **Counter-evidence** and open disputes carry forward to new revisions.
  A recorded retraction carries forward as well. A failed replication
  disputes the claim even when rights restrict the attempt. A valid
  settlement on the revision in force at that event closes objections
  known at that time. The trace retains authorized counter-evidence after
  settlement and later objections can reopen the dispute.
- **Doubt is cheap, certainty is not.** Anyone can record a dispute. Settling and
  retracting need a human receipt for that exact revision. An unconfirmed
  retraction counts as a dispute.
- **Derived claims** require each premise to be current, undisputed and
  supported. The trace lists reachable premises, their exact revisions and
  unresolved checks. Changed assumptions and an unsupported change of
  conclusion require more evidence.
- **Documented assumptions.** The `assumptions_tested` evidence field binds
  tested assumptions to digests of their exact IDs and wording. A stated
  assumption without tests or a mismatched digest leaves a gap. Older
  evidence records remain readable and need this metadata to support claims
  with tested premises.
- **Source locators and rights.** The trace reports authorized evidence
  locators, source references and edges. A policy check uses the exact span
  when a locator is available. If the policy cannot authorize the claim's
  sources, its body and linked material are withheld. A hidden contradiction
  still contributes an unresolved dispute.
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
- Claim assessment relies on authorized metadata and recorded evidence.
  Source-byte verification and whether a control or uncertainty method is
  appropriate remain independent checks (#15, #21, #25). The trace's
  scientific states do not convey publication authority or human approval.
- Two entries with the same second are ordered by position, but an `as_of` query
  cannot separate them.
