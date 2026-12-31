# Corrections

`oc.corrections` follows a correction, supersession, retraction, withdrawal or embargo change
to everything that depends on it. It says what may no longer be used in a fresh
answer and what people have to do. It changes no article and publishes no
notice. Refers to [#29](https://github.com/onConsensus/model/issues/29).

```bash
PYTHONPATH=src python -m oc corrections impact tests/fixtures/synthetic/corrections/correction.json --as-of 2026-03-10T00:00:00Z
```

```bash
PYTHONPATH=src python -m oc corrections public tests/fixtures/synthetic/corrections/correction.json --as-of 2026-03-10T00:00:00Z
```

```bash
PYTHONPATH=src python -m oc corrections nodes ../website --revision <commit> --as-of 2026-12-20T00:00:00Z
```

Exit codes of `impact`: `4` something is left to do or to settle, `0` nothing is.

## The record

`record.json` holds versions (`nodes`), what they depend on, and `events`. A
version is named by its digest. Entries are added and never edited, so the state
at any earlier time can be worked out again.
Use `--review-ledger` with `impact` or `public` to check the event's receipt with
the local human review registry.

An event has a target, affected lines, a private reason, the time it takes effect,
the time it was recorded, a successor and the receipt that authorizes it.

## States

| State | Usable in a fresh answer | Meaning |
|---|---|---|
| `current` | yes | |
| `recheck` | yes | Mentions something that changed, or uses other lines of it |
| `stale` | no | Something it relies on changed, however many steps away |
| `replaced` | no | A confirmed correction names a successor |
| `suspended` | no | An event is not confirmed, or a correction has no successor |
| `embargoed` | no | |
| `withdrawn` | no | A confirmed retraction or withdrawal |
| `unknown` | no | Something relies on it, but it is not recorded |

**Doubt works at once and trust needs a receipt.** Anyone's event stops the use of
its target. Only a receipt for that exact event names a replacement or shortens an
embargo. Without one, an embargo can only become longer.

States are worked out from the events. No task has to finish first, and reporting a
task as done never makes an old version usable.
An embargo or lost dependency applies to the whole affected version, even if a
separate correction applies to just a few lines. Supersession replaces the
whole version. An event that names an unrecorded target stays unresolved.

A successor that was itself replaced leads to the last one. A loop, two different
successors, or a successor that is not usable give no successor and a code.

## Two times

`--as-of` is the time asked about, `--known-at` the time of the knowledge. A
retroactive correction leaves the answer of that day as it was and shows it as
`stale` by what is known now. Archived answers and decisions are kept. They get no
task. For a fresh answer, use the present as `--known-at`.

## What people have to do

1. `revoke` the use of claims, cached answers, index entries and benchmark cases.
2. Only when every one is reported: `rebuild`, `answer_again`, `reindex`.
3. `review_text`, `review_claim`, `review_case` and `find_replacement` can start at
   any time.

Task IDs depend only on what has to be done and why, so a replay asks for nothing
new. The report lists owners with open tasks, and versions without an owner.
A completion must postdate the effective, recorded action cause. A rebuild,
reindex or regenerated answer completed before its revocations stays pending.
Filtering the report with `--since` keeps earlier revocation prerequisites.

## Two outputs

`impact` is private. `public` holds confirmed corrections with their approved note
and otherwise only says "unavailable". It leaves embargoed items out and gives no
reason. Neither shows the private reason of an event.

## For other areas

- `CorrectedClaims` wraps any core `ClaimStore`. Supply its `version_digest`
  callback when the caller can identify the exact revision being served. With
  only a claim identifier, a blocked candidate version keeps the claim from
  being treated as active.
- `Timeline.require_usable` refuses a version that may not be used.
- `withdraw_from` hands confirmed withdrawals to a store. The store of
  [#14](https://github.com/onConsensus/model/issues/14) removed the source and the
  answer made from it. Corrected sources are left to the operator, because the old
  text still answers for the time before.

## A trial on the website

An invented, unconfirmed withdrawal of one paper annotation at
`407419843836b239379ecd340e358ed49fcc5aee` reached 8 articles that rely on it, and
3 articles, 3 annotations and 2 reading lists that need a second look. None of the
17 has a recorded owner.

## Limits

- Only recorded dependencies are followed. `nodes` knows articles, annotations and
  reading lists. Claims, answers and benchmark cases have to be added by their areas.
- On the website, an article counts as relying on every annotation it links.
- Two events recorded in the same second are ordered by their ID.
- The decision type that confirms each kind of event is a proposal (`CONFIRMED_BY`).

## Summaries

Register a summary by its exact byte digest with kind `summary` and links to
the claims, citations or results on which it relies. A summary with no recorded
reliance stays unknown. A correction that touches any recorded dependency
requires the summary to be rebuilt, including summaries that mention
the changed source or rely on another span of it. Any dependent answer or
index entry that relies on the stale summary loses eligibility too. The impact
report orders revocation before rebuilding. Historical snapshots remain
queryable at their recorded cutoff.

A consumer serving current summaries must call `Timeline.require_usable`
at its current cutoff and execute the recorded revocation or repair steps in
its own store. The timeline computes eligibility and does not itself mutate
other stores. The editorial command can check an exact draft against the
same record.
