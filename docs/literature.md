# Literature

`oc.literature` compares the literature on one question and keeps disagreement
in view. Refers to [#20](https://github.com/onConsensus/model/issues/20).

```bash
PYTHONPATH=src python -m oc literature search tests/fixtures/synthetic/literature --as-of 2026-03-01T00:00:00Z --policy tests/fixtures/synthetic/literature/policy.json "Does Tidewheel lower latency in small groups?"
```

Exit code `4` means that nothing was found.

## Material

| File | Holds |
|---|---|
| `captures.json` | stored provider responses and held copies, see [bibliography](bibliography.md) |
| `notes.json` | methods, assumptions, results and limitations in a person's words, each with an exact place |
| `stances.json` | which note supports, opposes, limits or replicates another |
| `lexicon.json` | the names of each mechanism, population, assumption, outcome or concept |

`glossary_terms` turns the publication's glossary into lexicon entries. They are
all concepts, because the glossary does not say more.

## How a search works

1. **Read the question.** Identifiers, then the longest known names, then
   "as of 2023". `unread` lists the other words.
2. **Filter.** Notes need permission to use the copy they came from, before
   anything is ranked. If something was withheld, `codes` says so and why, but
   not what. `--hosted` needs a separate permission and drops titles.
3. **Rank works.** An identifier counts most, then named terms, rare title
   words and candidates from the retrieval area. `relevance` lists each reason
   with its weight. All versions of a work share one row.
4. **Look for disagreement.** This runs apart from the ranking, over all
   permitted notes. `against` lists every note that contradicts or limits a
   shown work, or that concerns the question. `ranked` is false when its own
   work is below the limit.

An assumption that contradicts the question lowers a work and is named, but the
work is not removed. A date in the question filters works by publication date.
Later notes that speak against them still appear in `against`.

`not_shown` counts works below the limit. `gaps` says what is missing in a row:
no copy, not read, no limitation recorded, no replication, unknown peer review,
a correction or a newer version. A stance from a machine is `proposed` and
never changes the replication status.

## Modes

| Mode | Uses |
|---|---|
| `exact` | identifiers and names in titles |
| `hybrid` | also notes, title words and semantic candidates |
| `reranked` | the hybrid list in another order |

A reranker may only reorder. `RecordedReranker` reads an order that a model
produced elsewhere for the same corpus digest. The built-in one prefers works
that cover more of the question.

## Measured on 20 invented questions

| | recall@5 | citation precision | opposing notes found | correctly empty |
|---|---|---|---|---|
| exact | 16/27 | 18/21 | 11/13 | 2/2 |
| hybrid | 27/27 | 30/47 | 13/13 | 2/2 |
| reranked | 27/27 | 30/47 | 13/13 | 2/2 |

- The first run gave hybrid 25/27, 28/49 and 11/13. It showed that questions
  without a lexicon term were refused, that a shown work's own disagreement was
  not listed, and that "report" counted as a title word. All three were fixed.
- These are development questions on 12 invented works that share the lexicon's
  vocabulary. The result says nothing about real literature.
- The built-in reranker did not improve anything here.
- Citation precision counts a cited result as wrong when it answers another
  question, for example another mechanism with the same outcome.

## Limits

- The retrieval area ([#14](https://github.com/onConsensus/model/issues/14))
  does not exist yet. Semantic candidates are tested with a stand-in.
- Notes and stances must be written by people. Nothing extracts them.
- A disagreement that nobody recorded as a stance is not found.
