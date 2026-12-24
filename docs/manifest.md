# Manifest

`oc.manifest` reads the website's evidence archive and describes how a run could
be reproduced. The website owns the archive; nothing here is a second registry.
Files are read and hashed. No study code runs, no archive is extracted and no
dataset is fetched.

## Commands

```bash
PYTHONPATH=src python -m oc evidence verify <website> methodology/evidence/<commit>
```

```bash
PYTHONPATH=src python -m oc evidence manifest <website> methodology/evidence/<commit> \
  --study <study> --run-record <path> --ledger <path> --policy <file> --as-of <time>
```

```bash
PYTHONPATH=src python -m oc replay-plan <manifest.json> --environment <environment.json>
```

`oc evidence catalog` indexes protocols, packages, result digests and editions.
`oc evidence latest` shows what the archive's index calls newest. That is a
separate question from which package an edition selected.

`0` means every required check passed, `3` that a check failed or the input was
refused, `4` that something is unknown, `5` that a policy denies an input.

## Record kinds

| Kind | Example |
|---|---|
| protocol | `methodology/<study>/protocol/v1.json` |
| implementation | a study's scripts |
| input | datasets, and everything below a package's `inputs/` |
| observation | results, receipts, run records and ledgers |
| release | edition manifests and publication issues |

A protocol copied into a package is an input of that run, not a second protocol.

## What a manifest says

It binds one study in one package: protocol, article, source commit, scripts,
inputs with their permission, toolchain, modules, seeds, parameters, run and
attempt, result, controls and ledger counts. Its digest covers all of it.

- **Run state**: `completed`, `failed`, `partial` or `unknown`. Without the run
  record the state is unknown, even if the package is intact. All attempts are
  listed, so a later success does not hide an earlier failure.
- **Evidence class** comes from the protocol copy inside the package. A study
  without a protocol is `unregistered`.
- **Same result, different run**: equal result digests do not merge packages.
  The manifest digests differ, and `differences()` names the members that do.
- **Numbers** outside canonical JSON (fractions, seeds above 2^53 − 1) are kept
  as strings with every digit.
- **Rights**: retrieval and reproduction are not granted by a licence field.
  Without a policy snapshot every input's permission is unknown. A dataset that
  the protocol does not declare is unknown as well.

Two gaps are always shown but do not fail a manifest: receipts name a runner
image without a content digest, and a module licence may lack a confirming person.

## What a replay plan says

The website's existing replay command, the state of each prerequisite (`MET`,
`UNMET`, `UNKNOWN`), the declared resource ceiling and the expected output.
`READY` needs every prerequisite `MET`; a machine nobody described is `BLOCKED`.

Two comparisons are listed. The exact one is the result's digest. The declared
one is the verdict of each control, which must agree too but never replaces the
first. A match shows a same-source replay. A plan is no permission to run, and
neither a plan nor a match is an independent reproduction.

## Limits

- Receipts are not signed. The checks show that records agree with each other,
  not who wrote them.
- The replay command itself was not run here.
- Rights use the snapshot policy of `oc.core.offline` until #5 provides an
  evaluator; `RightsContext` accepts any `RightsEvaluator`.
