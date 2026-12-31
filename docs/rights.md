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
5. **Grants.** Each exception binds the confirmed instrument digest, source
   digest, repository, revision, path, action, audience and validity window.
   The grant and instrument must name the same holder and `authority_ref`.
   The latter identifies the release owner whose receipt is required.

An `ALLOW` in the policy counts only with a `rights_interpretation` receipt
(see [review.md](review.md)) for the exact terms. A grant needs a
`rights_grant` receipt and an embargo lift needs an `embargo_lift` receipt
from its designated `authority_ref`. Editing the confirmed record changes
its digest. A grant or lift with unrecorded authority remains unresolved.

Positive grants default to `ALLOW`. A span grant covers that exact locator,
including the span digest. An applicable `DENY` covers an overlapping or
whole-file request and follows known copies of the restricted source. If an
approved `ALLOW` overlaps it, the use is denied with
`RIGHTS_GRANT_CONFLICT`. A pending restrictive grant blocks the use until
the restriction is resolved. Legacy digest-only grants remain readable.
To use them as exceptions, the owner must add `instrument_digest` and
`source_scope` and record a new receipt for the resulting grant digest.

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
- **Backdating.** The current policy cannot permit a use before `issued_at`.
  Its withdrawals still block backdated requests. Query an authorized,
  archived policy to investigate the rules in force at an earlier time.
- **Withdrawal of derived material.** `RightsPolicy.withdrawn_digests()`
  returns whole-source digests for invalidation, including the backing files
  of withdrawn ranges. The retrieval store purges those roots and their
  descendants when an operator submits the withdrawal. Path-only withdrawals
  are resolved by supplying the authorized source inventory, including known
  copies. A grant-only revocation requires reevaluation before reuse.
- An evaluation carries digests, clauses and reason codes. Supply
  `policy_revision` in the query and `--review-head` on the CLI to check
  externally trusted policy and ledger digests.

## Derived artifacts and audit commands

`oc rights POLICY QUERY --derived` checks the same action and audience on
every backing source in the artifact's declared lineage. Supply the active
policy digest, target artifact digest, and a lineage inventory mapping each
artifact to exact input digests. Source entries carry an exact source reference
and an optional line locator. A denied leaf blocks use. Missing provenance
or a cycle yields `UNKNOWN` when there is no definite denial. Allowed uses
carry the union of obligations and the earliest expiry.

`oc rights POLICY LINEAGE --revocations` returns the whole-source roots and
transitive descendants to purge. It lists revoked grant roots and their
descendants separately for reauthorization. The plan reads metadata and
leaves deletion to the consuming store. Source rights and review receipts
must also be checked when reading a derived object. An expired or withdrawn
human receipt can change effective rights while the policy digest stays the
same.

`oc rights POLICY QUERY --at UTC_INSTANT` adds a point to the history of the
pinned policy. Repeat `--at` to compare several instants. This report exits
with `NO_DECISION` and carries no live authorization. Supply `--reviews`
and a trusted `--review-head` to any mode that depends on human decisions.

## Consumer audit

| Consumer | Checked boundary |
|---|---|
| Retrieval | The gate checks action, evaluator revision and expiry before use. Derived cache reads recheck backing sources. Call `Store.reconcile` after a policy or review change to purge invalid vectors and cached descendants. |
| Model routing | Source rights are checked for each source at the task time. Hosted transfer also needs a live review receipt bound to the exact task and model card. Dispatch must supply a current task time and current policy and ledger snapshots. |
| Worker dispatch | `TaskAuthority` checks both local retrieval and storage for the exact task, role and snapshot. The launcher checks again before accepting output. A caller that omits `TaskAuthority` owns the staging authorization. |

Any shared live dispatch contract that pins the current review head and
supplies trusted time needs agreement across these consumers. Reports bind
the supplied lineage. Custodians must attest that its inventory includes
every dependency before using a decision or relying on a purge plan.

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
