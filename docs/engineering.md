# Engineering

`oc.engineering` answers three questions about a repository at one exact commit:
what can this change affect, what are these lines connected to, and why did a CI
run fail? Refers to
[#24](https://github.com/onConsensus/model/issues/24).

It reads files. It never builds, runs, checks out or changes the repository.

## Commands

```bash
PYTHONPATH=src python -m oc impact ../website --revision <commit> _includes/head.html
```

```bash
PYTHONPATH=src python -m oc source ../website --revision <commit> scripts/ci_lanes.py:40-60
```

```bash
PYTHONPATH=src python -m oc diagnose tests/fixtures/synthetic/engineering/include
```

```bash
PYTHONPATH=src python -m oc compatibility . --base <older-commit> --revision <newer-commit> src/oc/engineering/scan.py
```

The revision is a full commit ID; a branch name is refused. Uncommitted edits
are not seen. `fixture:<name>` reads a synthetic directory instead.

## Impact

Each affected file comes with the exact chain of references, by file and line,
that connects it to the change.

- `certain`: every reference in the chain is written out in the source. It
  means connected, not broken.
- `possible`: one reference depends on a value known only at run time, such as
  `{% include {{ name }} %}`, a glob, or a script that may write a data file.
- `unknowns` lists files that could not be read, dynamic references, deleted
  files still in use and changed code without a test.

How a file is affected decides what follows. A template changes how pages look,
not their source, so a listing that reads page titles is not affected.

For each workflow the result gives the path-filter outcome, and for each job its
needs, permissions and whether it runs anything affected. Local reusable workflow
calls and explicit `result.json` input paths have dedicated edges. Opaque archival
evidence is excluded from static source analysis.

`evidence` keeps the build, visual comparison and real-device check apart. All
start as `NOT_RUN`, and one never stands in for another.

## CI checks

A `check_record` holds what one run reported: run, attempt, commit, jobs, the
failing step and a redacted log. Someone collects it; nothing here calls GitHub
or reruns a job. A log line that looks like a secret or an address is refused.

| State | Meaning |
|---|---|
| `PASSED` | Ran and succeeded at the expected commit. The only state that satisfies a required check |
| `FAILED`, `TIMED_OUT` | Ran and did not succeed |
| `SKIPPED` | Its own condition was false |
| `BLOCKED` | A job it needs did not pass, or it waits for approval |
| `CANCELLED`, `PENDING`, `MISSING` | Did not finish, or is not in the run |
| `STALE` | Another commit, or a newer attempt exists |
| `UNKNOWN` | The record does not settle it |

GitHub lets a skipped job satisfy a required check. This does not.

A failure is `REPRODUCED` after a recorded repeat at the same commit fails with
the same nonempty diagnostic signature, and `FLAKY` if any recorded repeat
there passed. Blank excerpts or excerpts containing only timing or hash noise
leave reproduction `UNKNOWN`. Cyclic `needs` is refused; dependency evaluation
is iterative. Log, job and step fields with suspected credentials or terminal
controls are refused before analysis or display.

## Diagnosis

The log selects a family of failure. The source then has to show the defect.

- `SUPPORTED`: the source shows the defect and the failing job uses the file.
- `UNSUPPORTED`: only a lead. The file changed or the log names it.
- `TIED`: two causes score the same, so neither is picked.

Scores add 4 for a defect, 2 for a changed file, and 1 each for being named in
the log, being used by the job and matching the reported number exactly. No
cause is ever called confirmed: that takes a test that fails before the repair
and passes after it. Each supported cause proposes such a test where it can.
Study diagnosis compares actual input bytes with the declared SHA-256. Preview
diagnosis considers active width declarations, preserving source line numbers
when it excludes comments and strings. A dynamic-only workflow link leaves a
lead for a person to investigate.

`oc diagnose <bundle> --plan <job>` turns one supported cause into steps for
named roles. It writes no code for the repair, changes nothing, and leaves the
merge to a person. A path counts as protected unless the caller supplies the
sandbox area's list and the list says otherwise. It rechecks the cited source
span against the diagnosis before proposing any edit. The regression tests
execute only against disposable synthetic fixtures.

## Compatibility and maintenance

`compatibility` compares selected paths at two pinned revisions. It flags removed
Python declarations and changed signatures, classes, or decorators. For JSON
Schema it checks common narrowing changes such as required properties, enum
values, types and scalar limits. Changes to reference composition require human
review. The report includes line counts, reverse dependency counts and mapped
tests, plus unresolved links and workflow dependencies pinned to mutable tags.
An empty finding list is limited to the supported static checks. The command
returns `NO_DECISION` when review is needed.

### Results on the synthetic failures

| Case | Top cause correct | Proposed test fails before, passes after |
|---|---|---|
| Liquid include | Yes | Yes |
| Broken data join | Yes | Yes |
| Study change | Yes | Yes |
| CI lane | Yes | Yes |
| Preview width | Yes | Yes |
| Publication gate | Yes | Yes |

Top-1 match: 6 of 6. Regressions: none, as each test passes after its repair.
Reviewer time: **not measured**.

The same author wrote the cases and the rules, so this shows that the rules
work as meant, not how they do on unseen failures. That needs cases from #10.

## What is read

| Source | References found |
|---|---|
| Liquid and front matter | Includes, layouts and their defaults, `site.data`, collections, authors and series, assets |
| Sass | `@import`, `@use`, `url()` |
| Python | Imports, file names in strings, symbols with exact ranges |
| Ruby | Declaration and import patterns by default. `source --ruby-ast` uses the locally installed standard-library Ripper AST for the requested file |
| JavaScript, TypeScript, Go | Literal local imports, file references and selected declarations |
| Rust and C++ | Literal local modules or quoted includes and selected declarations |
| Package and build configuration | References to applicable Python, Ruby, Node, TypeScript, Go, Cargo and CMake configuration paths |
| Standalone HTML and CSS | Local resource and stylesheet references |
| Workflows | Triggers, path filters, `needs`, permissions, conditions, commands |
| Markdown | File names it mentions |

`methodology/evidence/` and `_third_party/` are listed but not read: they are
recorded copies, not live source.

## The index

`StaticIndex` implements the core `RepositoryIndex` protocol for software
references. `analyze` and `explain_lines` use that protocol and can consume the #4
site index. Directory targets
end in `/`. For Git, `blob_digest` is `git:<object ID>`; for a fixture it is
the SHA-256 digest.
If an authorized local Git snapshot lacks a blob, the index reports that file
as unavailable and continues reading the objects it has. It issues no fetch.

## Limits

- Diagnosis has not been tried on a real run: the website's logs were not
  accessible. Its log patterns may need adjusting to the real messages.
- Six families are known. Any other failure gives leads only.
- Python uses its standard AST. Ruby AST support requires a local Ruby
  installation. The cloud test environment used a recorded synthetic Ripper
  tree; the executable was unavailable. The remaining language adapters scan
  a subset of declarations and literal dependencies.
- API and schema findings identify potential compatibility changes. They do
  not check external consumers, dependency advisories or runtime behavior.
- The private CI delivery, CD01–CD03 and D09 references and authorized CI logs
  were unavailable. Independent diagnosis accuracy and reviewer time are open.
- A path assembled from variables is usually not found.
- A possible chain has at most one unsettled link. A change that needs two
  guesses to reach a file does not list it.
- YAML is a strict subset. A file outside it is listed under `unknowns`.
- Job conditions and branch filters are reported but not evaluated.
