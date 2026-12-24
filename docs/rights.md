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
5. **Grants.** A grant can supply what the terms do not, for exact digests,
   actions, audiences and dates. It must come from the same holder.

An `ALLOW` in the policy counts only with a `rights_interpretation` receipt
(see [review.md](review.md)) for the exact text of those terms. A grant needs a
`rights_grant` receipt. Editing either makes the receipt stale.

## Policy details

- **No order.** If two rules match a path, the answer is `RIGHTS_RULE_AMBIGUOUS`.
- **Copies.** `copy_depth` finds the original's path, so files under
  `methodology/evidence/<commit>/inputs/` keep the original's terms, embargo and
  withdrawal.
- **Mixed files.** Name every licence, or map lines in `spans`. A map is bound to
  one digest. After an edit the file is `RIGHTS_SPAN_STALE`.
- **Backdating.** A question about a time before `issued_at` is answered as of
  `issued_at`, so an earlier `as_of` cannot revive an expired grant.
- **Withdrawal of derived material.** `oc.rights.lineage.descendants` lists
  everything made from a withdrawn source. `oc.retrieval` purges it.
- An evaluation carries digests, clauses and reason codes, and no path or title.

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
- Within a policy's dates, `as_of` comes from the caller. Reissue the policy when
  a grant ends early, or withdraw the grant.
