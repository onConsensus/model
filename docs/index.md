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
  `paper_url` of the work it annotates. If more than one page claims an
  address, the index reports the conflict and requires a distinct locator.
- `oc index --graph` emits the `v1/index/graph` contract. It contains Git entry
  modes and object IDs, front matter key spans, publication pages, dependency
  edges and coverage. The default output is the smaller `v1/index/summary`.
- `--current refs/remotes/origin/main` refuses a commit that this ref has left.
- `oc index --from <older commit>` updates from an older index, checks its
  digest against a clean rebuild and reports changes, including lost
  addresses. Add `--graph` to print the verified graph itself.

## What it answers

| Field | Meaning |
|---|---|
| `via` | The chain of references, by file and line, from the page to the source |
| `entry` | The lines of a data file that this page's own key selects |
| `origin` | `generated` when the file names its script, `possibly_generated` when a script documents or may write it, otherwise `source` |
| `held` | Drafts, unpublished pages, unresolved publication values, future dates and embargoes |
| `certainty` | `possible` when one reference depends on a value known only at build time |
| `match` | `entry` when the page uses the very data entry, `file` when it only uses the file |
| `unknowns` | Dynamic includes, missing targets, address conflicts and files that could not be read |

`SiteIndex` implements the core `RepositoryIndex` protocol with the edge
conventions of [engineering](engineering.md), so `oc.engineering.analyze`
accepts it. Added relations: `links`, `entry` (reading list to article), `term`
(glossary), `next` (onward reading), `symlink` (a file alias to its in-tree
target) and `proves` (a timestamp or signature sidecar's filename association
with an article). The association does not verify a proof or signature.

## How it stays consistent

Reading a file depends only on its bytes and type. Everything that depends on
names is linked again each time. An incremental index therefore reuses facts by
blob and must equal a clean rebuild; the tests compare both after every kind of
edit.

A rename requires a unique removed and added path with the same object and
mode. The change report includes mode-only changes and tracks symlinks and
submodules. The index rejects layout and include cycles, including cycles
through in-tree file symlinks.

## Privacy

The index holds names, keys, addresses and line numbers. Titles, excerpts and
prose are never copied, including those of drafts and embargoed articles.

## Evidence at the pinned commit

Use a local copy of the exact website tree. The baseline regression checks
13 articles separately from 13 OpenTimestamps sidecars, resolves a paper's
annotation by `paper_url`, and traces a post through its layout and data.
To check update equivalence against the pinned commit's parent:

```bash
PYTHONPATH=src python -m oc index /path/to/website \
  --revision 407419843836b239379ecd340e358ed49fcc5aee \
  --from b70d2f65af9994dad8ecf87fe523a9db38e562ff
OC_WEBSITE=/path/to/website python -m unittest discover -s tests/index -t tests
```

A partial clone must already contain the required text objects. Missing blobs
and files above the parser's size limit appear in coverage. Missing site
configuration prevents indexing because publication rules cannot be inferred.

## Limits

- Conditions in templates are not evaluated: a source is listed if any branch uses it.
- Pages that a plugin creates, such as pagination, are not listed.
- `methodology/evidence/` and `_third_party/` are listed but not read. Any page
  Jekyll makes from an archived Markdown file is therefore missing.
- YAML uses the strict subset from [engineering](engineering.md). Unknown
  publication values are held rather than exposed through a public address.
  Boolean spellings such as `False`, `no` and `off` hold a page.
- Static Liquid includes, `link` and `post_url` references are resolved where
  the target is unambiguous. Dynamic expressions and unsupported URL
  overrides contribute uncertainty. The index records directory symlinks
  as inventory entries.
- `oc trace` is one command. The claims area needs `oc trace claim`, so both
  areas have to agree on who registers it.
