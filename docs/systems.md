# Systems

`oc.systems` compares mechanisms by the assumptions their guarantees rest on.
It covers distributed systems and governance (#11). It answers from recorded
cards, offline and without a model.

## Run it

```bash
PYTHONPATH=src python -m oc systems compare raft tendermint
```

```bash
PYTHONPATH=src python -m oc systems progress raft --assume progress_timing=ASYNCHRONOUS
```

```bash
PYTHONPATH=src python -m oc systems count tests/fixtures/synthetic/systems/case-tie-without-rule.json
```

| Action | Answers |
|---|---|
| `cards`, `card` | What is recorded, its sources and its gaps |
| `compare` | Which recorded assumptions match, differ or are unknown |
| `progress` | Whether a published progress guarantee carries over to stated conditions |
| `implementation` | What an implementation documents, next to the mechanism it names |
| `count` | The result of a small invented vote under the rule as written |
| `process` | Rules, stages, turnout and readings of one decision process |
| `claims` | A card as a core claim record with its sources |
| `graph` | Cards as typed claims in a claim graph |
| `verify` | Whether every cited line still matches a local checkout |

Exit code `4` means that the evidence does not allow a conclusion.

## Cards

A card has a fixed list of facets for its kind, in `vocabulary.py`. Each facet
is a statement with at least one citation, or a named gap. The loader refuses
anything else.

- **Statements are our own words.** The citation holds a source, a line range
  and the digest of those lines, not a quotation.
- **Only values are compared.** `compare` never compares sentences. `SAME` means
  that the recorded values match, not that one guarantee implies the other.
- **Evidence has a level.** `PRIMARY` was written by the authors or maintainers,
  `IMPLEMENTATION` is code or its documentation, `EVIDENCE` is a recorded result
  and `SECONDARY` is an annotation. Comparisons that rest on an annotation
  carry `SYSTEMS_SECONDARY_ONLY`.
- **A paper that could not be read is a work, not a source.** It is listed as
  `NOT_RETRIEVED` and supports nothing.
- **An implementation is a separate record.** Its conformance is always
  `NOT_ASSESSED`, and a mechanism's guarantees are not copied to it. For example,
  the etcd library documents that a membership change takes effect when applied;
  the Raft dissertation says when appended.

Nothing here describes what onConsensus runs. Writing about a protocol is not
evidence of using it.

## Progress

`progress` returns `CONDITIONAL` only if the fault model, timing, membership and
quorum are all recorded, all stated by the reader, and equal. Unknown timing
always gives `UNKNOWN`.

## Cards in the claim graph

`oc systems graph`, `oc crypto graph` and `oc formal graph` write typed claims for
the [claim graph](claims.md) (#7). Without `--onto` they start a new graph.

```bash
PYTHONPATH=src python -m oc systems graph raft --at 2026-12-25T00:00:00Z --valid-until 2027-06-25T00:00:00Z
```

Use `--onto GRAPH` to extend a graph and `--report` to see only what would change.
Write the output to a new file, not over the one it reads.

| In the card | In the graph |
|---|---|
| Card or implementation | Subject, such as `protocol/raft` |
| Facet | One claim, `systems.raft.quorum`, with the facet as predicate |
| Comparable values | A `category` object. Without any, the object is `true`: the statement as worded |
| Facets that a guarantee rests on | Assumptions, `stated`. Unrecorded ones are named in the qualifier |
| Citations | Sources with basis `STATED` |
| Gap | No claim. The report lists it |

- **A citation is not evidence.** Claims start as `hypothesis`, or as `theorem` or
  `observation` if a [dossier](formal.md) supports it. No evidence, review,
  approval or publication is written, so no exported claim is `supported`.
- **The setting is `editorial`** for cards. A simulation or field result cannot
  support one directly.
- **Exporting again adds nothing** unless something changed. A changed statement,
  assumption, source or validity gives a new revision, and so does a change below
  a derived claim.
- **Doubts are kept.** The graph records disputes per revision, so a new revision
  of a doubted claim starts as disputed, even if the doubt was settled before. A
  person settles it again.
- **A statement that a card no longer makes** is disputed with
  `SYSTEMS_NO_LONGER_STATED`. Only a person can retract it. A card that is gone
  altogether is not noticed.
- **A person may raise the nature** of a claim. The export keeps that until the
  statement changes.
- Observations and distinctions are not exported: they hold several statements.

## Votes and institutions

- A missing tie rule is never filled in. Every way of breaking the tie is tried;
  if they disagree the result is `UNDETERMINED` and all results are listed.
- The winner's share is given over continuing ballots and over all ballots. It is
  left out if it depends on a tie that no rule settles.
- Proposal, adoption and implementation each need their own evidence.
- Conflicting readings of a rule are kept side by side. None is preferred.
- Legitimacy is reported as recorded. No combination of steps or turnout
  produces it.
- `card` lists questions for the gaps. Questions assert nothing.

The Maine and EEC Council observations keep their original scope and say what
they do not cover.

## Data

`src/oc/systems/data/evidence.json` lists sources as core `SourceRef` values at
exact revisions, so the index (#4) can resolve them.

To check the citations, clone the listed repositories at the listed revisions
into `<directory>/<owner>/<repository>` and run:

```bash
PYTHONPATH=src python -m oc systems verify <directory>
```

## Known gaps

- The original papers were not reachable when the cards were written. Cards for
  PBFT, HotStuff, Ouroboros, proof of work, FLP, CAP and others rest on
  onConsensus annotations, and Viewstamped Replication on one article.
- Civic selection by lot has no source yet. Its card is mostly gaps.
- Narwhal and Tusk, Egalitarian Paxos and leaderless consensus have little more
  than their fault model or status.
- Quorum enumeration stops at 12 members, and cases at 8 options.
