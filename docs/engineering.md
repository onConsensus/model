# Engineering

`oc.engineering` answers two questions about a repository at one exact commit:
what can this change affect, and what are these lines connected to? Refers to
[#24](https://github.com/onConsensus/model/issues/24).

It reads files. It never builds, runs, checks out or changes the repository.

## Commands

```bash
PYTHONPATH=src python -m oc impact ../website --revision <commit> _includes/head.html
```

```bash
PYTHONPATH=src python -m oc source ../website --revision <commit> scripts/ci_lanes.py:40-60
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
needs, permissions and whether it runs anything affected.

`evidence` keeps the build, visual comparison and real-device check apart. All
start as `NOT_RUN`, and one never stands in for another.

## What is read

| Source | References found |
|---|---|
| Liquid and front matter | Includes, layouts and their defaults, `site.data`, collections, authors and series, assets |
| Sass | `@import`, `@use`, `url()` |
| Python | Imports, file names in strings, symbols with exact ranges |
| Ruby, JavaScript, Go | Imports, file names in strings, symbols by first line |
| Workflows | Triggers, path filters, `needs`, permissions, conditions, commands |
| Markdown | File names it mentions |

`methodology/evidence/` and `_third_party/` are listed but not read: they are
recorded copies, not live source.

## The index

`StaticIndex` implements the core `RepositoryIndex` protocol until #4 provides
one. `analyze` and `explain_lines` need only the protocol. Directory targets
end in `/`. For Git, `blob_digest` is `git:<object ID>`; for a fixture it is
the SHA-256 digest.

## Limits

- Only Python is parsed fully. Ruby, JavaScript and Go use patterns, so unusual
  syntax can be missed.
- A path assembled from variables is usually not found.
- A possible chain has at most one unsettled link. A change that needs two
  guesses to reach a file does not list it.
- YAML is a strict subset. A file outside it is listed under `unknowns`.
- Job conditions and branch filters are reported but not evaluated.
