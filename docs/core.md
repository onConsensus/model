# Core

`oc.core` holds the v1 contracts and the smallest complete task: explaining a
synthetic claim from exact evidence, offline and without a model.

## Run it

Python 3.12 is the only requirement.

```bash
python -m unittest discover -s tests
```

```bash
PYTHONPATH=src python -m oc validate tests/fixtures/synthetic/core/supported/task.json
```

```bash
PYTHONPATH=src python -m oc explain tests/fixtures/synthetic/core/supported
```

Output is one deterministic JSON document. Exit codes: `0` success, `2` usage,
`3` refused input, `4` no decision, `5` denied by policy.

## Contracts

| Contract | Meaning |
|---|---|
| `Task` | A bounded request with exact sources, policy digest, time and budget |
| `SourceRef` | A content-addressed source. It grants no right to read it |
| `Decision` | One machine check: `PASS`, `FAIL` or `UNKNOWN`, with reason codes |
| `Receipt` | The replayable result, with its own digest |

Points that are easy to miss:

- `subject` is an addition to the members listed in #2. A task has to say what
  it asks about.
- `policy_revision` is the digest of the policy snapshot, not a label.
- `revision` is `git:<full object ID>` or `fixture:<name>`. Branch names are refused.
- `ANSWERED` requires every required decision to pass. Only an `ANSWERED`
  receipt carries assertions.
- An assertion has a **basis**: `STATED`, `INFERRED`, `MEASURED`, `REPRODUCED`,
  `HUMAN_APPROVED` or `READER_VISIBLE`. The last four need a source of a fitting
  kind. That is necessary, not sufficient: the claims, review and
  reproducibility areas decide whether a record really establishes the basis.
- An answer lists every basis it does **not** establish under `unknowns`.
- `Decision` cannot represent a human decision. #6 owns that contract.
- A receipt digest shows that the receipt is unchanged. It does not show who
  made it: receipts are not signed.

Statuses other than `ANSWERED`: `NO_DECISION` (evidence is missing, stale,
disputed or unknown), `DENIED` (a policy says no), `FAILED`, `CANCELLED`.

## Errors

A refusal is an `OcError` with a reason code, a detail and a location. Details
never quote the offending value, which may be private. Core codes are in
`oc.core.errors.Reason`; each area adds its own with an `<AREA>_` prefix.

## Interfaces for other areas

`oc.core.interfaces` defines what areas offer each other. `oc.core.offline` has
deterministic versions of the first three to build against.

| Protocol | Owner |
|---|---|
| `SourceResolver` | core |
| `RightsEvaluator` | rights (#5) |
| `ClaimStore` | claims (#7) |
| `ReviewRegistry` | review (#6) |
| `RepositoryIndex` | index (#4) |
| `Retriever` | retrieval (#14) |
| `CaseScorer` | evaluation (#10) |
| `EventSink` | operations (#27) |

These shapes are the maintainer's proposal. An owner who needs a change should
say so on the pull request before building on it.

## Add an area

1. Create `src/oc/<area>/__init__.py` and `extension.py` with
   `EXTENSION = Extension(area="<area>", ...)`. `src/oc/core/extension.py` is the example.
2. Put schemas in `contracts/v1/<area>/<name>.schema.json` with the matching
   `$id`. Shared types: `../core/common.schema.json#/$defs/digest` and others.
3. Create `tests/<area>/__init__.py` containing `import oc_testing`.
   Use `oc_testing.Case` and its `assertReason`.
4. Check the registration with `python -m oc info`.

No shared file needs editing.

## Limits

- Everything is synthetic. No real claim, right or source has been evaluated.
- `SnapshotPolicy` is a fixture format, not an interpretation of any licence.
- The process that runs `oc` is trusted. Isolation of untrusted work is #12.
