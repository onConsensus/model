# Index

`oc.index` explains the static publication at one exact commit: which files make
a page, and which pages a file can reach. Refers to
[#4](https://github.com/onConsensus/model/issues/4).

It reads Git objects. It never checks out, renders, evaluates Liquid, runs a
plugin or changes the repository.

## Commands

```bash
PYTHONPATH=src python -m oc index ../website --revision <commit>
```

```bash
PYTHONPATH=src python -m oc trace page ../website --revision <commit> /papers/paxos-made-simple/
```

```bash
PYTHONPATH=src python -m oc trace source ../website --revision <commit> _data/glossary.yml:60
```

- A page is named by its address, a redirect, its source path, or the
  `paper_url` of the work it annotates.
- `--current refs/remotes/origin/main` refuses a commit that this ref has left.
- `oc index --from <older commit>` updates from an older index, compares the
  result with a clean rebuild and lists the changes, including lost addresses.

## What it answers

| Field | Meaning |
|---|---|
| `via` | The chain of references, by file and line, from the page to the source |
| `entry` | The lines of a data file that this page's own key selects |
| `origin` | `generated` when the file names its script, `possibly_generated` when a script documents or may write it, otherwise `source` |
| `held` | Why a build may leave the page out: draft, unpublished, a future date or an embargo |
| `certainty` | `possible` when one reference depends on a value known only at build time |
| `match` | `entry` when the page uses the very data entry, `file` when it only uses the file |
| `unknowns` | Dynamic includes, missing targets, address conflicts and files that could not be read |

`SiteIndex` implements the core `RepositoryIndex` protocol with the edge
conventions of [engineering](engineering.md), so `oc.engineering.analyze`
accepts it. Added relations: `links`, `entry` (reading list to article), `term`
(glossary), `next` (onward reading) and `proves` (timestamp or signature to
article).

## How it stays consistent

Reading a file depends only on its bytes and type. Everything that depends on
names is linked again each time. An incremental index therefore reuses facts by
blob and must equal a clean rebuild; the tests compare both after every kind of
edit.

A rename is claimed only for an unchanged blob. A cycle of layouts or includes
is refused.

## Privacy

The index holds names, keys, addresses and line numbers. Titles, excerpts and
prose are never copied, including those of drafts and embargoed articles.

## Evidence at the pinned commit

`407419843836b239379ecd340e358ed49fcc5aee`, 25,105 files, about 5 seconds:

- 13 articles and 13 timestamp files in `_posts/`, kept apart.
- 954 addresses predicted. All 954 exist in an independent Jekyll 3.10.0 build
  of the same tree. The build used Ruby 3.3 and left out
  `methodology/evidence/`.
- The build made four files the index does not predict: the second page of the
  article list, the theme's `style.css`, `sitemap.xml` and `redirects.json`.

To repeat the baseline test, point `OC_WEBSITE` at a local clone:

```bash
OC_WEBSITE=../website python -m unittest discover -s tests
```

## Limits

- Conditions in templates are not evaluated: a source is listed if any branch uses it.
- Pages that a plugin creates, such as pagination, are not listed.
- `methodology/evidence/` and `_third_party/` are listed but not read. Any page
  Jekyll makes from an archived Markdown file is therefore missing.
- YAML is the strict subset of [engineering](engineering.md). At the pinned
  commit two YAML files are outside it and appear under `unknowns`.
- `oc trace` is one command. The claims area needs `oc trace claim`, so both
  areas have to agree on who registers it.
