# Rights

`oc.rights` answers one question: may this audience use this exact source, or
these lines of it, in this way? The answer is `ALLOW`, `DENY` or `UNKNOWN`.
Only `ALLOW` permits the use.

```bash
PYTHONPATH=src python -m oc rights tests/fixtures/synthetic/rights/website/policy.json tests/fixtures/synthetic/rights/website/allowed.json --reviews tests/fixtures/synthetic/rights/website/reviews.json
```

Exit codes: `0` allow, `5` deny, `4` unknown. Without `--reviews` the same
question is `UNKNOWN`, because nobody has confirmed how the licence is read.

## How a decision is made

The nine actions (`acquire`, `store`, `index`, `embed`, `retrieve_local`,
`transfer_hosted`, `commercial_reuse`, `train`, `redistribute`) are separate.
Permission for one never implies another. Checks run in this order, and the
first group that finds a problem decides:

1. **Policy.** It must be the exact revision asked for, for this project, and in date.
2. **Exclusions.** A withdrawal denies at every time. An embargo denies until its
   date, and after that stays `UNKNOWN` until an `embargo_lift` receipt dated
   after it. The caller supplies `as_of`, so a date alone proves nothing.
3. **Audience.** Unknown audiences get nothing. Sensitivity is the stricter of
   what the caller declares and what the policy records.
4. **Terms.** Line overrides come before the file's rule. If a request touches
   several terms, all of them must allow it.
5. **Grants.** A grant can supply an exception for exact digests, actions,
   audiences and dates. The grant and the relevant instrument must name the
   same holder and `authority_ref`. The latter identifies the release owner
   whose receipt is required.

An `ALLOW` in the policy counts only with a `rights_interpretation` receipt
(see [review.md](review.md)) for the exact terms. A grant needs a
`rights_grant` receipt and an embargo lift needs an `embargo_lift` receipt
from its designated `authority_ref`. Editing the confirmed record changes
its digest. A grant or lift with unrecorded authority remains unresolved.

## Policy details

- **No order.** If two rules match a path, the answer is `RIGHTS_RULE_AMBIGUOUS`.
- **Copies.** `copy_depth` finds the original's path, so files under
  `methodology/evidence/<commit>/inputs/` keep the original's terms, embargo and
  withdrawal.
- **Mixed files.** Name every licence, or map lines in `spans`. A map is bound to
  one digest. Copy-local spans can add restrictions to the original terms.
  After an edit the line map is `RIGHTS_SPAN_STALE`.
- **Exclusion scope.** Declare `"digest_scope": "whole_source"` for a nonempty
  exclusion `digests` list. Use `spans` with `source_digest`, `start_line`
  and `end_line` to exclude a byte-pinned line range. An overlapping query,
  including a whole-file request or a byte-identical copy, inherits that
  exclusion. Older policies must disambiguate bare digest lists before use.
- **Backdating.** A question about a time before `issued_at` is answered as of
  `issued_at`, so an earlier `as_of` cannot revive an expired grant.
- **Withdrawal of derived material.** `RightsPolicy.withdrawn_digests()`
  returns whole-source digests for invalidation, including the backing files
  of withdrawn ranges. The retrieval store purges those roots and their
  descendants when an operator submits the withdrawal. Path-only withdrawals
  need to be resolved against an authorized inventory. A grant-only
  revocation invalidates the permission and requires cached uses to be
  checked against the new policy.
- An evaluation carries digests, clauses and reason codes. Supply
  `policy_revision` in the query and `--review-head` on the CLI to check
  externally trusted policy and ledger digests.

## The website policy in the fixtures

`tests/rights/website.py` proposes a reading of the website's licence files at
`4074198`. It is a **proposal by a machine and not legal advice**. All
receipts beside it are invented.

| Material | Terms |
|---|---|
| Markdown and images | CC BY-SA 4.0 |
| Code, stylesheets, workflows | MIT |
| Generated results, receipts, manifests, run records | CC0 1.0 |
| Layouts, `_data/`, protocols, claims, schemas | both CC BY-SA and MIT must allow |
| `inputs/` copies | those of the file they copy |
| `_third_party/`, input datasets, the withdrawn legacy study | holder unknown, nothing allowed |
| Logo and favicon | reuse denied |

Of the 25,105 files tracked at that commit, none matches two rules. 5,370 match
no rule, for example Go modules, feeds and fonts, and stay `UNKNOWN`.

## Limits

- **Owner decisions:** confirm or correct each reading; state whether training,
  embedding of CC BY-SA text and hosted transfer are allowed; confirm the five
  third-party licences and the dataset terms.
- A copy of embargoed text under a new path, with different bytes, is not recognised.
- Within a policy's dates, authorization callers supply a trusted evaluation
  time, the current policy and the current review head. The policy checks
  source metadata. The caller must attest exact source and span bytes before
  use. Actual rights-holder identities and any delegated authority must come
  from trusted records outside the public repository.
