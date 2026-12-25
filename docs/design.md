# Design

`oc.design` checks a study plan before any case runs, freezes its list of cases
and settles every one of them afterwards. It never starts a study, and a passing
review is not an approval.

## Commands

```bash
PYTHONPATH=src python -m oc design review <plan.json> --registrations <records.json>
```

```bash
PYTHONPATH=src python -m oc design cases <plan.json>
```

```bash
PYTHONPATH=src python -m oc design account <ledger.json> <outcomes.json or ledger.jsonl>
```

`oc design diff <old> <new>` checks an amendment, `oc design checklist <plan>`
lists what is left before a run, and `oc design protocol <website> <path>` reads
a registered website protocol. Exit codes are those of `oc evidence`.

## A plan

The [plan contract](../contracts/v1/design/plan.schema.json) covers question,
hypothesis and null, estimand and population, units and dependence, factors,
baseline, controls, allocation, repeats, cases, size, uncertainty, endpoints,
multiplicity, stopping, exclusions, missingness and data exposure.

Rules read the members with a fixed vocabulary. They cannot judge the prose: a
person has to confirm that the two agree.

| Class | Can support |
|---|---|
| `exploratory` | exploration |
| `retrospective` | description |
| `confirmatory`, `replication` | confirmation, if every rule passes |

Points that are easy to miss:

- **Size**: a sample needs a power or precision target. An enumeration needs a
  reason why power does not apply; "exhaustive" alone is not one.
- **Dependence**: if rows are clustered, the uncertainty method must name the
  same cluster.
- **Multiplicity**: the family is every primary endpoint times every contrast.
- **Holdouts**: one that was scored before cannot confirm anything again, also
  if it was scored under another study.
- **`causal_effect_identified`** refers to the frame that was run. An effect
  inside a simulation is not an effect outside it.

A plan does not contain the time of its registration or first result, because it
must not change once registered. Those facts are in separate registration
records that name the plan's digest.

## Cases

A grid lists factors, levels and the constraints that rule combinations out. The
expansion must give exactly `planned_cases`, or it is refused. Identifiers come
from a template, so they are the same every time.

Accounting gives each planned case one final state: `completed`, `censored`,
`zero_response`, `inconclusive`, `failed`, `skipped`, `missing`, or `unrecorded`
if it has no row. A sweep is complete only if every planned case has an output.
Censored, empty and undecided cases have one: they are results. Failed and
skipped cases stay in the planned denominator.

The last attempt decides, and earlier ones are listed. Two outputs for one case
are refused, because someone could then choose between them.

## Amendments

A registered plan changes only through a new version that names its predecessor's
digest and every changed member. If results were seen first, the new version can
no longer be confirmatory.

## Registered website protocols

They are read as they are and never rewritten. Much of a protocol is prose, so
the view lists the members a person has to read. When the prose changes the
number of cases, the count is unknown until a reader states the rule as a grid.
That grid is refused unless it gives the registered count.

## Limits

- Structured members are trusted. A plan that says `outcome_dependent: false`
  and describes the opposite in prose passes.
- Whether 20 days are enough is not calculated here. See `oc.statistics` (#15).
- Registration times come from the record. Nothing here verifies the commit.
