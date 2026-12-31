# Research editions

`oc.editions` traces one version of a research edition to its protocol, article,
package, result, approvals and publication, and says what is missing. It reads
the website's records and never changes a status, publishes or approves.

## Commands

```bash
PYTHONPATH=src python -m oc edition trace tests/fixtures/synthetic/editions/root experiment-synthetic-coin --version 1.0 --as-of 2026-03-01T00:00:00Z --observations tests/fixtures/synthetic/editions/observations.json --label rehearsal
```

```bash
PYTHONPATH=src python -m oc edition workflows tests/fixtures/synthetic/editions/root
```

Exit code `0` means the records agree, `3` that they do not or that `--label` is
untrue, and `4` that something required is unknown.

The same trace is available as `oc edition-trace`. Use `--revision <full SHA>`
with a local Git repository to read the exact website snapshot. The shared
`oc trace` namespace is owned by the website index.

## States

| State | Means |
|---|---|
| `rehearsal` | A run of the process. It can never be released |
| `candidate` | Recorded, not published. An outdated article makes the trace fail |
| `reviewed` | A candidate whose exact digest has a `scientific_review` in the review registry |
| `released` | Published at or before `--as-of` |
| `superseded`, `withdrawn` | Replaced by a later edition that was itself published by then. The successor's relation and the predecessor's recorded link are compared |

The website has no `reviewed` state. `recorded_status` always shows what the
website's own index says.

The `live` label requires a released edition, a successful Pages postverify at or
after its recorded publication, and a matching served digest observed at or
after that deployment. When the served observation includes a commit, it must
match the deployment. A verified rollback is recorded separately as
`publication.state = "rolled_back"`. A released article's published post is used
for the prose check when it exists, even if a draft copy remains.

## Two lineages

An edition names one package. Later packages can hold a byte-identical result
from another commit and run. The trace shows the edition's package and the newest
one side by side, and counts packages with the same result. Equal results do not
make two packages one. Packages whose receipt has no completion time are counted
separately, because nobody can say whether they are newer.

## Three things called publishing

| | Name | Says nothing about |
|---|---|---|
| Research edition | tag `edition/<study>/v<version>` | whether the site shows it |
| Site deployment | a Pages workflow run | whether any science was reviewed |
| Publication issue | tag `edition-<number>` | whether a listed article's research was released |

`oc edition workflows` explains each step, marks the one with a human approval, and
reports any difference from the workflow files. It starts nothing.

## Recorded inputs

- `observations`: tags, releases, deployments and served files that someone saw,
  each with a time. The newest observation for the expected tag or release
  controls the verdict. Equal-time contradictory observations cannot establish
  a release. The observed release must agree on publication time and contain
  the edition asset's exact digest.
- `--reviews` reads the #6 human decision ledger. `--decisions` still accepts the
  older decision snapshot. Python callers may supply a `ReviewRegistry`.
- Provenance files are parsed as run records. The recorded attempt and source
  must match the edition entry. The primary run must also match the package
  receipt and, when supplied, its digest and recorded run dates.

An approval counts for the exact edition digest it names. One for another digest is
shown and refused. An approver who is also the author is reported as not
independent. Traces name roles and no people.

## Limits

- The legacy decision snapshot and imported publication observations are trusted
  inputs. The trace checks agreement between records and does not authenticate
  the people or services that produced them. Use the #6 ledger for current
  role and receipt validation.
- Dates before `--as-of` come from the records. Choose the appropriate Git
  snapshot to see article bytes from an earlier revision.
- The newest lineage is based on dated archive receipts. It is not approval for
  automatic substitution of that package or independent reproduction.
- Of the workflow files, only job names and `needs` are compared.
