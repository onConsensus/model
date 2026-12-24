# Contributing

Read [docs/architecture.md](docs/architecture.md) first, then
[docs/core.md](docs/core.md) for how to add an area.

## Rules

- **This repository is public.** Commit only code, schemas, documentation and
  synthetic fixtures. Never commit credentials, private links, record
  identifiers, reviewer material or text from unpublished drafts.
- **One writer per area.** Stay inside the paths your issue lists. Ask the
  workspace maintainer for changes to root files, `core` or shared contracts.
- **Use a topic branch and a small pull request.** Do not merge your own work.
- **Write "Closes #n" only** when every acceptance item is met. Otherwise write
  "Refs #n" and say what is missing.
- **Unknown is not a pass.** Refuse with a reason code when a check cannot run.
- **Stay offline.** Tests may not use the network, the clock or a model. The
  test support module stops connections that leave the machine.

## Tests

- Tests use `unittest` and must pass with no package installed.
- Every feature needs a positive fixture and a negative or stale one, and a
  test that a replay gives identical bytes.
- Fixtures live in `tests/fixtures/synthetic/<area>/`. Say in the fixture that
  it is invented. Generate digests with a script and test that the committed
  files match it, as `tests/core/bundles.py` does.
- Assert the reason code, not the message.

## Before a pull request

```bash
python -m pip install --require-hashes -r requirements-dev.txt
```

```bash
ruff check . && ruff format --check . && mypy && python -m unittest discover -s tests
```
