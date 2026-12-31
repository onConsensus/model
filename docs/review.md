# Review

`oc.review` records who was asked to decide something, what they decided, and
whether that decision counts. It never makes a decision, assigns a person or
posts anything.

```bash
PYTHONPATH=src python -m oc reviews tests/fixtures/synthetic/review/pending/reviews.json --as-of 2026-01-15T12:00:00Z
```

Exit code `0` means all recorded requirements are approved. Exit code `4`
means a requirement is unresolved or the ledger lists none. The report
contains subject digests, roles, reason codes and the ledger head.

Use `--subject-digest SHA256_DIGEST` to inspect receipts for an exact artifact,
including stale approvals and blocking objections. The report includes the
decision role, times, receipt digest and reason codes. It omits identities,
permalinks and decision text. The audit exits with `NO_DECISION`.

## The ledger

A ledger is an append-only list. Each entry names the digest of the one before.
This detects broken links and reordering. Supply `--head` from trusted storage
to detect truncation or replacement, including a self-consistent rewritten
history. A mismatch returns `REVIEW_LOG_BROKEN`.

| Entry | Meaning |
|---|---|
| `identity` | A pseudonymous participant, and the person answerable for it (`controller`) |
| `subject` | One exact revision that needs decisions |
| `contribution` | Who wrote or ran that revision, and their execution evidence |
| `assignment`, `recusal` | Who was asked for an independent decision, and who stepped back |
| `receipt` | A decision a person made elsewhere, with a permalink and their exact words |

A receipt that does not count stays in the ledger with the reasons. This keeps
a machine's claim to have approved something visible as exactly that.

## Decisions

| Type | Role | Independence |
|---|---|---|
| `editorial_acceptance`, `dispute_resolution` | editor | not an author |
| `editorial_sole_owner` | editor and release owner | none, while no second editor exists |
| `scientific_review` | scientific reviewer | full |
| `replication_confirmation` | verifier | full, with evidence from another run |
| `model_qualification` | verifier or scientific reviewer | not an author |
| `claim_retraction` | editor | none |
| `rights_interpretation`, `rights_grant`, `embargo_lift`, `register_confirmation`, `release`, `hosted_transfer` | release owner | none |
| `generation_activation`, `generation_reinstatement`, `operations_restart`, `policy_activation` | operator or release owner | none |
| `qualification_run`, `supervised_use`, `investment_scope` | release owner | none |

**Full** independence needs an assignment, and no shared authorship, execution
or evidence. If nobody recorded who wrote the subject, independence is unknown
and the decision does not count.

Editorial and scientific decisions have different types and roles. No editorial
receipt can raise a scientific or replication requirement.

The research custodian records who controls the held sources and review
records. A `research_custodian` identity has no decision capabilities by
virtue of that role. The author supplies the work and its provenance.
Scientific reviewers independently assess scientific claims. Editors decide
editorial acceptance within the assigned scope.

## Rules that are easy to miss

- **People, not accounts.** An AI or a second account shares the independence of
  the person who controls it, including through chains of linked accounts.
  The owner of an AI author is an author. Each human in a controller chain
  needs the required capability at decision time. Removing it anywhere in
  the chain invalidates existing approvals, even if it is later restored.
- **Exact words.** The only accepted statement is
  `oc-decision: APPROVE <type> <subject digest>`, alone. "LGTM", quotations,
  conditions and edited comments are `REVIEW_CONSENT_AMBIGUOUS` or
  `REVIEW_SOURCE_EDITED`. A sole owner adds the website's disclosure line.
  A collector should record `source.posted_at` and the canonical permalink.
  A timestamped statement must match the decision time and may be used for
  only one receipt. Older receipts without capture timestamps remain
  readable. Their attribution depends on the collector.
- **Objections block.** A `REJECT` from someone with the role removes all
  approvals of that decision, even when they are not independent. A person
  can replace their own receipt with an explicit reference. A clear
  `WITHDRAW` without a reference ends that person's applicable earlier
  decisions for the same digest and decision type. The original receipts
  remain in the audit history. An expired, conflicted, stale or otherwise
  ineffective approval cannot clear a recorded objection.
- **Changed subjects.** A decision covers one digest. A new revision starts with
  every decision pending and `REVIEW_SUBJECT_CHANGED`.
- **As of.** A query for an earlier time ignores everything recorded later.
  Role and assignment prerequisites apply at decision time. Later conflicts,
  recusals and capability revocations can end an approval. Restoring a
  capability requires a fresh decision.

## Limits

- The ledger is evaluated offline. A pinned head establishes the exact
  supplied record, while human attribution still depends on trusted capture
  of the source statement and identity. Keep the real ledger and its
  independently recorded head with the owner, outside this repository.
- Sealed-suite custody and qualification-result receipts remain pending
  until the owner defines the named custodian and evaluator authorization
  and coordinates the handoff contract with #30.
- An undeclared relationship between two people cannot be detected.
- The people, roles and decision types are a proposal. The owner has not
  confirmed them, and no real person or decision is recorded here.
