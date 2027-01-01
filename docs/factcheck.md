# Fact check

`oc.factcheck` compares what an article states with recorded evidence and lists
what a person has to look at. It never edits the article and never closes a
review. Refers to [#23](https://github.com/onConsensus/model/issues/23).

```bash
PYTHONPATH=src python -m oc factcheck review tests/fixtures/synthetic/factcheck/article.md tests/fixtures/synthetic/factcheck/evidence.json --policy tests/fixtures/synthetic/factcheck/policy.json --as-of 2026-03-01T00:00:00Z
```

```bash
PYTHONPATH=src python -m oc factcheck coverage ../website --revision <commit> <study>
```

Exit codes of `review`: `3` the article contradicts its evidence, `4` something
is open, `0` nothing is open.

## How it works

1. **Plan.** Sentences, table cells, captions, figures and equations are listed
   with their lines and digest.
2. **Join.** `evidence.json` is written by a person. It binds a place in the
   article to facts. A fact names the exact source and a JSON pointer.
3. **Read again.** The source is read on every run, after the rights area allows
   it and the digest agrees. If the field now holds another value, the fact is
   stale and nothing is compared with it.
   Numeric values and denominators each need a machine-readable JSON pointer.
   Prose locators remain leads for human review. Malformed pointers, duplicate
   JSON keys and deeply nested records leave the check open.
4. **Compare**, each question on its own.

| Question | Compares |
|---|---|
| `value`, `rounding`, `scale` | The number at the precision shown. Both common rules for a tie are accepted. A factor of ten, 60, 1024 or 3600 is called a scale error |
| `unit` | The unit after the number, or in the table header. `0.041 s` agrees with `41.25 ms` |
| `denominator`, `missing_cases` | "38 of 40", and whether left-out cases are mentioned |
| `statistic` | Median against mean |
| `scope` | "all" is wider than "most", "most" than "some" |
| `inference` | "caused" is stronger than "lower", "lower" than "associated" |
| `population`, `assumption` | Whether the recorded words appear |
| `axis`, `legend` | Text in an SVG, and the legend against the data table |
| `statistics` | An assessment from the statistics area ([#15](https://github.com/onConsensus/model/issues/15)), named by its digest |
| `uncertainty` | Whether an uncertainty disclosure appears when a reviewer marks it as required |

The queue is ordered by severity. `high` means a reader could be misled. `low`
means that nobody has bound the statement to evidence yet. Every entry has the
lines, original span digest and rendered digest observed, and the known source
revision, path, digest, field and value expected. Questions of
meaning are assigned to a technical reviewer.

If `reviewed_digest` is recorded, any later change of that text reopens it.

## What the website's result bindings cover

The website's `scripts/check_experiment_rendering.py` stays the only judge of
its bindings. `coverage` explains what a pass means. A binding proves the value,
and the unit or denominator only if its template prints them. It never proves
the words around it: how general the sentence is, whether it claims a cause, who
was studied and under which assumptions.

At `407419843836b239379ecd340e358ed49fcc5aee`:

| Study | Claims | In the text or a bound table | Unit recorded, not printed by the binding | Places next to a quantifier or a word of effect |
|---|---|---|---|---|
| `experiment-validator-return` | 28 | 27 | 12 | 8 of 14 |
| `experiment-quorum-availability` | 45 | 38 | 28 | 9 of 14 |

These are places to read. None of them is known to be wrong.

## Limits

- Words are matched by lists in `plan.py`. An unusual wording is missed, and
  "all" in "all in all" is found. A person decides.
- "Not", "never" and "no" are always sent to a person.
- Only text inside an SVG is read. Bars, lines and positions are not measured, and
  a bitmap is reported as unreadable.
- Equations are listed, not checked.
- The nearest number is compared mechanically. More than one numeric expression
  in an anchor leaves a review item open. Bind each fact to the narrowest place
  that states it. Counts expressed as percentages need an explicit denominator.
- The evidence file is trusted for scope, effect, population and assumptions.

## Technical dossier

Generate a technical dossier beside the ordinary evidence queue. The original
website binding checker retains authority for its result bindings.

```bash
fixture=tests/fixtures/synthetic/factcheck-dossier
PYTHONPATH=src python -m oc factcheck dossier "$fixture/article.md" "$fixture/request.json" --policy "$fixture/policy.json" --as-of 2026-03-01T00:00:00Z
python tests/factcheck/benchmark_dossier.py
```

The dossier identifies candidate theoretical, experimental and interpretive
statements, and lists factual-looking sentences it could not classify. It
keeps byte digests of the exact source line spans. Its coverage counts use
locally defined, unambiguous linked footnotes. Citation support and quotation
accuracy still come from the citations dossier. Topic cues and article-type
section checks are review leads. A section heading and content establish
presence only.

To start, use a request with the exact draft digest, an article type
(`experiment`, `theory` or `review`), and empty `symbols`, `bindings` and
`charts` arrays. Copy candidate IDs from the report to bind an abstract claim
and a results statement to the same recorded fact. Both use the existing
numeric, scope, denominator and qualification checks. A binding cites an
exact source and JSON pointer. After access and digest checks, the dossier
records the outcomes independently with both locations. A changed draft
leaves the supplied bindings stale.

Notation checks cover simple single-letter identifiers in equations and
explicit declarations like `\\(n\\) denotes the run count`. An unknown
identifier or conflicting declaration goes to a technical reviewer.
Markdown table IDs and HTML figure IDs can be cited as `Table #identifier`
and `Figure #identifier`. The chart record binds an image and a specific table
column to a revision of structured data. It checks ordered tick values for an
axis whose recorded ticks are equally positioned, checks its domain and bar
baseline, and compares the numeric table cells in order. A rate needs a
recorded denominator for each plotted value and its matching table value.
Denominators can appear as `95% of 40` or in a separate table column named by
`denominator_column`. The dossier does not read axis
geometry from rendered graphics or verify that the graphics were generated
from the chart record. Use the existing queue to check text inside a pinned
SVG, and have a person inspect the figure geometry.

Unit comparison applies the conversion before rounding, using exact ratios
for supported time, byte and compatible rate units. At exact ties, the
existing half-up and half-even policies both remain acceptable. Unsupported
conversions stay in the review queue.

The dossier CLI returns 3 for a conflict, 4 for an open finding, and 0 when
its configured checks found no issues. These results are advisory. Keep
the draft, sources and reports local. The CLI policy snapshot is intended
for offline fixtures. An authorized caller can supply a rights evaluator and
source resolver to the Python interface.
