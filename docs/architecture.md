# Architecture

onConsensus Intelligence answers research and engineering questions about the
onConsensus publication from exact, permitted evidence. It proposes; people
decide. The programme is defined in
[#1](https://github.com/onConsensus/model/issues/1).

## Shape

```text
Task ──► control plane ──► Receipt
          │  validate contract and version
          │  check rights, revision, time, budget
          │  route (deterministic checks before any model)
          ├─► evidence   read-only sources, verified by digest
          ├─► workers    disposable, isolated, no network
          └─► inference  optional local adapters, never required
```

Everything that can change an answer is in the task: exact source digests, the
policy digest, the time (`as_of`) and the budget. So a receipt can be replayed.

## Areas

Each area owns four paths: `src/oc/<area>/`, `contracts/v1/<area>/`,
`tests/<area>/` and `docs/<area>.md`. One writer owns an area at a time.

| Area | Issues | Purpose |
|---|---|---|
| `core` | #2 | Contracts, digests, errors, extension points, offline claim explanation |
| `sandbox` | #12 | Writer leases and disposable workers |
| `router` | #19 | Model registry and deterministic routing |
| `engineering` | #24 | Change impact and CI diagnosis |
| `runtime` | #28 | Inference adapters and capacity protocol |
| `recovery`, `index`, `rights`, `review`, `claims`, `retrieval`, `evaluation`, `operations`, … | #3–#27 | Owned by the other sessions; see each issue |

The root configuration (`pyproject.toml`, `requirements-dev.txt`, `.github/`,
`tests/oc_testing.py`) and `core` belong to the workspace maintainer. An area
does not need to edit them: see [core.md](core.md#add-an-area).

## Invariants

1. Unknown is not a pass. A required check that did not run, or could not
   decide, leaves the receipt at `NO_DECISION`.
2. Rights are checked before a source is opened, not after.
3. No contract can express an approval by a machine, and no tool can publish,
   merge, spend, train or deploy.
4. The website repository, Drive and all other product inputs are read-only.
5. Only synthetic fixtures and sanitized receipts are committed. Nothing here
   links to or names private records.
6. The core runs offline with the standard library and no model.

## How `main` was created

The repository was empty at intake. The repository owner authorized one minimal
initial commit on `main` in the task that started this work. That commit,
`e6f300d`, contains only `README.md` and `.gitignore`. Every later change uses
a topic branch and a pull request that its author does not merge.

## Decisions

- [0001: Standard library core and schema subset](adr/0001-stdlib-core.md)
- [0002: Canonical JSON and digests](adr/0002-digests.md)
- [0003: Versions and compatibility](adr/0003-versions.md)
- [0004: Areas as discovered extensions](adr/0004-extensions.md)
