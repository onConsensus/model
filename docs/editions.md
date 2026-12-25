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

Issue #22 calls the command `oc trace edition`. Two other open branches already
define `trace`, and the program refuses a repeated name, so it is `oc edition trace`.

## States

| State | Means |
|---|---|
| `rehearsal` | A run of the process. It can never be released |
| `candidate` | Recorded, not published. An outdated article makes the trace fail |
| `reviewed` | A candidate whose exact digest has a `scientific_review` in the review registry |
| `released` | Published at or before `--as-of` |
| `superseded`, `withdrawn` | Replaced by a later edition that was itself published by then |

The website has no `reviewed` state. `recorded_status` always shows what the
website's own index says.

`live` is a label and not a state. It holds only for a released edition when the last
deployment passed its check after publication and the served manifest is the
recorded one.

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
  each with a time. Anything not observed stays unknown.
- `decisions`: human decisions, for use until the review registry (#6) is
  connected. Any `ReviewRegistry` works in its place.

An approval counts for the exact edition digest it names. One for another digest is
shown and refused. An approver who is also the author is reported as not
independent. Traces name roles and no people.

## Limits

- The decisions file is trusted. It checks digest and time, not whether the person
  was allowed to decide.
- Dates before `--as-of` come from the records. Files are always read as they are
  in the checkout, so an old `--as-of` does not restore an old article.
- Of the workflow files, only job names and `needs` are compared.
