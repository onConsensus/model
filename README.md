# onConsensus Intelligence

A local, read-only research and engineering assistant for the
[onConsensus](https://github.com/onConsensus/website) publication. It answers
questions such as "Which experiment, code revision and review support this
statement?" and shows the evidence for every part of the answer.

The programme is described in
[the master architecture issue](https://github.com/onConsensus/model/issues/1).
Work arrives through topic branches and reviewed pull requests.

This repository is public. Private research, reviewer material and credentials
must never be committed here.

## Try it

Python 3.12 is the only requirement. There is no network access and no model.

```bash
PYTHONPATH=src python -m oc explain tests/fixtures/synthetic/core/supported
```

```bash
python -m unittest discover -s tests
```

- [Architecture and invariants](docs/architecture.md)
- [Contracts, interfaces and adding an area](docs/core.md)
- [Contributing](CONTRIBUTING.md)

Status: early foundation, tested on synthetic fixtures only. No model or answer
has been qualified for use.
