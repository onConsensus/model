# Statistics

`oc.statistics` checks what aggregated counts support, estimates an effect with
the right kind of uncertainty, and applies the rule that was registered for it.
Inputs are totals. Rows about people never enter, and reports name no case.

## Commands

```bash
PYTHONPATH=src python -m oc statistics assess tests/fixtures/synthetic/statistics/difference.json
```

```bash
PYTHONPATH=src python -m oc statistics family tests/fixtures/synthetic/statistics/family.json
```

```bash
PYTHONPATH=src python -m oc statistics leakage tests/fixtures/synthetic/statistics/splits-leaking.json
```

## Two answers

The **verdict** says whether the analysis is sound. The **outcome** says what a
sound analysis found: `SUPPORTED`, `REFUTED` or `INCONCLUSIVE`. An unsound one is
`NOT_EVALUABLE`. A refuted or undecided claim is a complete result and exits
with `0`.

## Bind an assessment to a registration

`assess` compares the result with the rule and dates declared in its input.
Supply `--plan` and `--registrations` to check the immutable plan and its
registration history too. In that mode, the plan must commit to the exact rule
and analysis scope before the first result. A changed rule, mismatched design
scope or post-hoc amendment blocks a confirmation.

The [rule commitment contract](../contracts/v1/statistics/rule_commitment.schema.json)
contains the scope, decision thresholds, arm order and missing-block bounds. It
excludes observations and dates. Put its digest in the design plan's
`analysis_rules` mapping under the rule ID before any result is seen.

```bash
fixtures=tests/fixtures/synthetic/statistics
PYTHONPATH=src python -m oc statistics rule-digest "$fixtures/proposed-rule.json"
PYTHONPATH=src python -m oc statistics assess "$fixtures/registered-analysis.json" \
  --plan "$fixtures/registered-plan.json" --registrations "$fixtures/registered-history.json"
```

## Three kinds of uncertainty

| Source | Meaning | Interval |
|---|---|---|
| `enumeration` | every case was seen | none; one would claim a doubt that does not exist |
| `monte_carlo` | the simulation is finite | shrinks with more simulation, and says nothing about the world |
| `sampling` | units were drawn from a population | the only one that can speak for more than was observed |

## Methods

| Estimate | Method |
|---|---|
| proportion | Wilson score; Clopper-Pearson as a reference function |
| difference of two groups | Newcombe hybrid score |
| paired difference | Bonett-Price adjusted Wald, exact McNemar p-value |
| mean of independent blocks | Student's t |
| proportion in clusters | ratio estimate with between-cluster variance and design effect |
| family of tests | Holm or Bonferroni |

When observed blocks or clusters have no between-unit variation, the report
keeps the point estimate and leaves its interval unavailable. A missing
interval leads to an inconclusive sampling or Monte Carlo result.

The calculations use fractions and 50-digit decimals, not binary floating point,
so every machine gives the same digits. Output is rounded to six decimals;
decisions use the unrounded values. An interval's confidence is divided over the
comparisons of its family. A p-value is reported unadjusted.

## What stops a conclusion

- Counts that do not add up to the planned number, or an arm without responses.
- Rows that depend on each other, analysed as if they did not.
- Cluster counts supplied without a declared clustering unit.
- Observed block values outside the bounds supplied for their sensitivity analysis.
- A claim about another population or a longer horizon than was observed.
- A selection by outcome, or generalizing from people who chose to take part.
- A causal claim from an observational design or with known confounders.
- Several comparisons without a correction.
- A rule that was fixed after the result. Without a registered rule there is an
  estimate but no outcome.

**Missing units** enter the sensitivity analysis. For two independent arms it
checks each possible allocation and both extreme event rates. For paired data
it checks the widest interval for each possible difference among the missing
pairs. For missing block means it checks every mix of the declared low and high
values. The lowest lower endpoint and highest upper endpoint occur at those
assignments because the lower endpoint is concave and the upper is convex.
The report includes that interval envelope alongside the range of completed
point estimates. An outcome counts only if it survives the full envelope.

A family of tests keeps the tests that gave no result. They are never
significant, and they still count towards the correction.

## Leakage

Three overlaps between development, evaluation and confirmation cases are
counted separately: the same identifier, the same group, and the same content
under another name. A missing group or content digest is unknown, not clean.

## Limits

- The input is trusted. If a request calls a convenience sample random, nothing
  here can tell.
- A clustered difference between two arms, and unequal block weights, have no
  method yet. The first is refused.
- Near-duplicates have different content digests and are not found.
- Two populations are the same only if their descriptions are the same text.
- The optional plan check uses the supplied registration metadata. It does
  not authenticate the register or determine whether the prose matches the
  structured plan. The private P03, P04, E03 and E04 references were unavailable.
