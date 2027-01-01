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

## Synthetic statistical reference cases

These commands take bounded, explicitly synthetic aggregates and return a
deterministic report with an input digest, calculation scope, assumptions and
limitations. A successful calculation does not adjudicate a scientific claim.

| Command | Reference calculation | Example result |
| --- | --- | --- |
| `binomial` | One-sided exact binomial test size and prospective power at a fixed alternative, with a worst-case Wilson precision target | Size 1/16 and power 81/256 from four trials |
| `bayes` | Integer-shape beta-binomial update, posterior and predictive summaries, and equal-tailed credible interval | A uniform prior and one success give Beta(2, 1) and a 3/4 posterior probability above 1/2 |
| `effect` | Risk difference, risk ratio, odds ratio and Newcombe interval for independent arms | Risk difference 1/5 and risk ratio 4/3 |
| `sensitivity` | Pattern-mixture bounds over specified missing-outcome risk shifts | The illustrative difference can range from −3/10 to 7/10 |
| `meta` | Inverse-variance common-effect or DerSimonian–Laird random-effects aggregation, with Q, I² and τ² | Two invented studies give Q = 8, I² = 7/8 and τ² = 7/4 |
| `identify` | Backdoor adjustment in a supplied finite directed acyclic graph | A common cause must be blocked when it opens a backdoor path |

Run the reference cases from the repository root.

```bash
export PYTHONPATH=src
fixtures=tests/fixtures/synthetic/statistics/reference
for action in binomial bayes effect sensitivity meta identify; do
  python -m oc statistics "$action" "$fixtures/$action.json"
done
python -m oc statistics identify "$fixtures/unadjusted.json"
```

The power calculation uses the exact one-sided rejection region at the
specified null boundary and alternative. The Wilson precision calculation
uses a continuous worst case at probability 1/2. The Bayesian posterior
uses positive integer beta shapes and reports a prior-only result when no
trials are observed. Its credible interval describes posterior probability
under the model. The sensitivity bounds describe a range under the
specified missing-risk shifts and omit sampling uncertainty.

A candidate adjustment set must contain observed variables, exclude
post-treatment descendants and block all backdoor paths. A witness uses the
moralized ancestral graph, where edges can represent shared children.
Identification is conditional on the submitted graph, consistency, positivity
and selection assumptions. The command checks neither the truth of the graph
nor other identification strategies. Heterogeneity summaries assume supplied
study estimates have comparable effects and independent errors. Pooling
abstains with missing required assumptions. The random-effects interval is
a normal approximation that does not propagate uncertainty in estimated τ².

Method references include Greenland, Pearl and Robins, *Causal Diagrams for
Epidemiologic Research* (1999), and DerSimonian and Laird, *Meta-analysis in
clinical trials* (1986). [Causal diagrams](https://doi.org/10.1097/00001648-199901000-00008) · [Random-effects method](https://doi.org/10.1016/0197-2456(86)90046-2)

## Audit an observed run

A rule may also pin `planned_units` in the same analysis-unit denominator
as `accounting.planned`. A registered assessment using that pin needs
`--execution`. The execution record points to the exact plan digest and the
digest of the submitted analysis and records the observed time, interim looks
and stop reason. A registered fixed-sample assessment abstains for an uncertain
stop, refuses an outcome-dependent stop or a mismatched record, and leaves a
result inconclusive when it misses a registered precision target. Sequential
designs need a compatible sequential inference method. The audit checks
supplied records and does not authenticate when or how the study was performed.

```bash
export PYTHONPATH=src
fixtures=tests/fixtures/synthetic/statistics/execution
python -m oc statistics assess "$fixtures/analysis.json" --plan "$fixtures/plan.json" \
  --registrations "$fixtures/history.json" --execution "$fixtures/record.json"
python -m oc statistics assess "$fixtures/analysis.json" --plan "$fixtures/plan.json" \
  --registrations "$fixtures/history.json" --execution "$fixtures/outcome-stop.json"
```

The optional observation `dependence` declaration can be pinned with the rule.
Declare `paired` for matched binary outcomes. For `repeated` observations
give one aggregate per independent block and name the grouping unit.
Assessment includes nonresponders in completion bounds, withholds complete-pair
sampling p-values when outcomes are missing, and marks incomplete enumerations
inconclusive. Families can check a supplied `claimed_significant` flag against
the unrounded adjusted p-value and the complete planned family. A missing test
cannot be called significant.
