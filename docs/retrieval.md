# Retrieval

`oc.retrieval` finds text for a task among the sources the task lists. Rights are
decided before anything is ranked. The answer names places, never quotes them.

```bash
PYTHONPATH=src python -m oc retrieve tests/fixtures/synthetic/retrieval/answered --query "leader quorum"
```

Exit codes: `0` found, `4` `NO_DECISION`, `5` every listed source is denied.

A bundle holds `task.json`, `policy.json` ([rights](rights.md)), `reviews.json`
([reviews](review.md)), `catalog.json` (when each source was recorded, and its
purposes), `sources/` and optionally `graph.json` ([claims](claims.md)). The task
has to request the tool `retrieve`. The command indexes in memory and keeps nothing.

`ANSWERED` means that permitted text was found. It does not mean the text is right.

## Order of work

1. **Filter.** Only listed sources count, matched on project, repository, revision,
   path and digest. Then withdrawal, rights for each block of 20 lines, time,
   correction and purpose. The task's `actor_role` is the audience.
2. **Rank.** Sources named by path, file name, ID or digest come first. The rest is
   BM25 over words, fused with optional vectors by reciprocal rank. An optional
   reranker may reorder the first 50.
3. **Add counter-evidence.** Known contradictions of the results are appended past
   the limit, with the role `counterevidence`. If one cannot be shown, the result
   is `NO_DECISION` and says only that something is missing.
4. **Decide again.** If the permitted set changed meanwhile, the answer is refused.
   `texts()` also decides again before it releases text, and asks separately for
   text that would go to a hosted model.

## What a caller learns about refused sources

One set of codes for the whole request. No title, path, digest or count.

- Word statistics cover permitted blocks only, so scores reveal nothing either.
- A source that is indexed but not listed changes no byte of the output.
- `RETRIEVAL_REVISION_STALE` is given only to someone who may read the other version.
- `RETRIEVAL_COUNTEREVIDENCE_INCOMPLETE` does reveal that a contradiction exists.
  Hiding that would present a disputed result as a clean one.
- `RETRIEVAL_WITHDRAWN` answers for a digest that the caller already has.

## Models

There are none by default. An embedder or reranker is a local object passed in by
the caller, and one marked `hosted` is refused. That mark is a declaration: this
code cannot see what an object does. Text needs `embed` permission before an
embedder sees it. If a model fails, word search still answers, a code says so, and
that answer is not cached.

## Storage and removal

`Store(directory)` keeps one SQLite file for each project and sensitivity, plus a
control file for withdrawals. A directory inside a Git checkout is refused, except
below `.oc/` or `var/`. `Store()` stays in memory.

Vectors, rankings and other derived artifacts are stored with their origins and
policy revision. An artifact goes in the most sensitive partition it draws on, and
is returned only if every source behind it may still be used.

| Event | Call | Effect |
|---|---|---|
| Withdrawal | `withdraw(digest, reason, at)` | The source, all copies and everything made from it are removed. Only digest, reason and time remain, and the digest is refused from then on |
| Correction | `supersede(old, new, at)` | What was made from the old source is removed. The old source still answers for times before `at` |
| Changed policy or review | `reconcile(gate)` | Removes what may no longer be kept |

A withdrawal is recorded first, so an interrupted one is already effective and is
finished when the store is next opened. Files are then rewritten, so removed text is
not left in free pages.

Run `reconcile` with the audience that is allowed to hold the store. A narrower
audience would remove everything it may not read.

## Limits

- Removal covers these files. It does not reach backups, file system snapshots, the
  blocks of an SSD, or anything already given to a caller.
- Nothing connects a withdrawal in the policy to `withdraw`. The policy blocks use at
  once, and an operator has to run the removal.
- Rankings are not cached for a source where the policy differs between lines.
- Cached rankings accumulate until a policy change or withdrawal removes them.
- Every permitted block is considered for each query. This suits the sources of one
  task: 200 website pages took about 0.4 seconds. A larger set has not been measured.
- Search quality has not been evaluated. The fixtures test rules, not relevance.
