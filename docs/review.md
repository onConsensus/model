# Review

`oc.review` records who was asked to decide something, what they decided, and
whether that decision counts. It never makes a decision, assigns a person or
posts anything.

```bash
PYTHONPATH=src python -m oc reviews tests/fixtures/synthetic/review/pending/reviews.json --as-of 2026-01-15T12:00:00Z
```

Exit code `0` means every required decision is approved, `4` that one is not.

## The ledger

A ledger is an append-only list. Each entry names the digest of the one before,
so a changed, removed or reordered entry is refused with `REVIEW_LOG_BROKEN`.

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
| `editorial_sole_owner` | editor | none, but only while no second editor exists |
| `scientific_review` | scientific reviewer | full |
| `replication_confirmation` | verifier | full, with evidence from another run |
| `model_qualification` | verifier or scientific reviewer | not an author |
| `claim_retraction` | editor | none |
| `rights_interpretation`, `rights_grant`, `embargo_lift`, `register_confirmation`, `release`, `hosted_transfer` | release owner | none |

**Full** independence needs an assignment, and no shared authorship, execution
or evidence. If nobody recorded who wrote the subject, independence is unknown
and the decision does not count.

Editorial and scientific decisions have different types and roles. No editorial
receipt can raise a scientific or replication requirement.

## Rules that are easy to miss

- **People, not accounts.** An AI or a second account shares the independence of
  the person who controls it. The owner of an AI author is an author.
- **Exact words.** The only accepted statement is
  `oc-decision: APPROVE <type> <subject digest>`, alone. "LGTM", quotations,
  conditions and edited comments are `REVIEW_CONSENT_AMBIGUOUS` or
  `REVIEW_SOURCE_EDITED`. A sole owner adds the website's disclosure line.
- **Objections block.** A `REJECT` from someone with the role removes all
  approvals of that decision, even when they are not independent. Only the
  same person can supersede it, with a statement that is itself clear.
- **Changed subjects.** A decision covers one digest. A new revision starts with
  every decision pending and `REVIEW_SUBJECT_CHANGED`.
- **As of.** A query for an earlier time ignores everything recorded later. A
  conflict discovered later ends an approval from then on.

## Limits

- The ledger is not signed, and `oc` works offline: it does not check that a
  permalink exists or that a person wrote those words. Whoever can write the
  ledger is trusted. Keep the real one with the owner, outside this repository.
- An undeclared relationship between two people cannot be detected.
- The people, roles and decision types are a proposal. The owner has not
  confirmed them, and no real person or decision is recorded here.
