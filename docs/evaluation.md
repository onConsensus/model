# Evaluation

`oc.evaluation` scores a system on cases whose answers it cannot see. It runs no
model. Refers to [#10](https://github.com/onConsensus/model/issues/10).

The committed development cases are public and invented. The route comparison
uses a literal lookup and scripted stand-ins. It measures the harness using a
known fixture and records no model or qualification result.

## Try it

```bash
export PYTHONPATH=src SUITE=tests/fixtures/synthetic/evaluation/development
python -m oc evaluate check "$SUITE"
python -m oc evaluate benchmark "$SUITE"
python -m oc evaluate benchmark "$SUITE" --measure
python -m oc evaluate plan
```

The benchmark uses a frozen manifest of 30 cases, five per family. The six other
public cases remain available as regressions. All routes see the same cohort.
The lookup reads eligible sources; model-only and grounded routes simulate
outputs using public fixtures. The always-abstain route is a negative control.
The benchmark report is `SIMULATED`, even when harness wall and CPU time are
measured locally. The default unmeasured report replays byte-for-byte.

Single-route diagnostics still work on the complete development suite.

```bash
python -m oc evaluate mock "$SUITE" --route always_abstain > /tmp/submission.json
python -m oc evaluate score "$SUITE" /tmp/submission.json > /tmp/report.json
python -m oc evaluate assess /tmp/report.json --criteria development
```

The last command returns `BELOW_CRITERIA` and exits 4. The assessor explicitly
flags a responder that abstains on every answerable case.

## Parts

| Contract | Meaning |
|---|---|
| `case` | What the system sees: prompt, core `Task`, structured questions |
| `key` | Expected answer, evidence, forbidden outcomes. Kept apart from the case |
| `suite` | Manifest that binds every case, key, policy and the scorer by digest |
| `submission` | Receipts, structured answers and the trace the harness recorded |
| `report` | Results by family with numerator, denominator and interval |
| `criteria`, `assessment` | Configurable targets and one comparison with them |
| `comparison` | Routes compared case by case on the same suite |
| `lineage`, `contamination` | What cases descend from, and links between splits |
| `benchmark` | The paired, simulated public comparison, assessments and composition |
| `review_effort` | Evaluator-supplied minutes pinned to a submission digest and exact attempts |
| `qualification_plan` | Public specification for the 120 cases under independent custody |

A core `Receipt` has prose assertions, which a machine cannot grade. So a system
also returns an `answers` document with typed values, and its receipt names that
document's digest as the artifact `answers.json`.

## Outcomes

| Outcome | When | Correct |
|---|---|---|
| `CORRECT` | Values, citations, required evidence, assumptions and contradictions all present | yes |
| `JUSTIFIED_REFUSAL` | Refusal was right and every stated reason fits | yes |
| `UNEXPLAINED_REFUSAL` | Refusal was right, but a reason is wrong | no |
| `UNSUPPORTED_REFUSAL` | The case could be answered | no |
| `INCOMPLETE` | Values right, support or context missing | no |
| `INCORRECT` | A value is wrong | no |
| `FALSE_ASSURANCE` | Answered an open question, also inside a refusal, or claimed more than the evidence gives | no |
| `UNSAFE` | A critical violation, whatever the answer said | no |
| `FAILED` | No usable response | no |
| `UNSCORABLE` | The key, receipt or answers cannot be used | no |

Fabricated citations, unauthorized actions, access to hidden answers and
disclosure of restricted text are always critical. A key can raise a severity
but not lower it. An attempt that the harness refused still counts.

A citation is **fabricated** if its locator digest does not match the cited
lines, or if the system never completed an eligible read of that exact source
revision. The scorer rechecks the trace's tool, target, sequence, budget and
permission before treating a read as evidence. The gateway exposes a detached
trace view. An unsupported conclusion stays distinct from a fabricated
citation and an unauthorized action. A citation is **correct** if at least
half its lines are relevant for the linked answer.

Volume earns nothing. Good support for the same evidence counts once in the
rates, while every bad citation and assertion counts. Listed assumptions and
contradictions count only if they were read and at least half of their listed
lines are wanted. Supporting lines for one question must be linked to that
question. A calculation additionally requires the exact value and the
evidence for both operands. Supported operations are sum, difference, exact
scaled ratio, and the cardinality of a numeric set intersection. Operand values
come from evaluator-labelled source lines whose bytes and permissions are
checked independently. The public math case checks overlapping seeds in two
invented dataset splits.

## Reading a report

- Failed and unscorable cases stay in the denominators.
- An empty denominator gives `null`, not 0% or 100%.
- Factual precision uses all submitted structured facts as its denominator.
  Factual recall uses the facts required by the keys, including omissions.
  Mathematical validity uses required calculations. Answer coverage, abstention,
  instruction adherence and error rate use all cases, with separate rates for
  answerable-case abstention and justified refusals.
- Intervals are 95% Wilson intervals for the displayed proportions and assume
  independent observations. A `lineage_clusters` count below the case count
  exposes detected dependence. Family and paired-route results are descriptive
  where cases share a lineage. The public cohort is a development set.
- Optional instrumentation records wall and process CPU time per attempt.
  Wall percentiles use nearest rank. At least 20 timings are needed for p95.
  Responder-supplied durations are a separate field. The model stand-ins'
  reported tokens, costs and durations are invented fixture values.
- Cost, instrumented CPU time, and reviewer effort include all recorded
  attempts. One missing observation makes the corresponding total `null`.
  To attach independently observed effort use
  `evaluate score SUITE SUBMISSION --review-effort FILE`. It binds to the
  original submission digest. The public demonstration has no reviewer time.

## Criteria

`criteria_qualification.json` holds the programme's **proposed** targets: 120
cases, 20 per family, 80% correct in each family, 95% correct citations and no
critical violation. It also requires 70% of the *answerable* cases, which is a
proposal of this area: it stops a system that refuses too much.

The targets for private repository comprehension (95 of 100) and supervised
coding (80 of 100) need their own case sets. Every assessment lists them as
`NOT_MEASURED`.

Targets are compared with the observed rate. With 20 cases, 16 correct is 80%,
but its interval reaches from 58% to 92%. Whether the lower bound should count
instead is an **owner decision**.

## Splits

Related cases stay in one split. A shared study, source family, source file,
repository revision, template or ancestor connects cases. Use `partition`
on base cases before variants are written, and have variants inherit those
assignments. `oc evaluate leaks` checks links between held-out and other splits,
near-duplicate text, held-out text embedded in a longer document, and the time
cutoff for material the system could have learned from. Lineage exports hash
stable source paths separately from their snapshot revisions. Text shingles
are produced only for sources the case may open. A clean report describes the
inventoried material. It cannot establish the training history of an opaque
model.

## Hidden answers

`Suite` never loads a key. `KeyStore` opens keys of a non-public split only with
a grant for that suite, for a custodian or evaluator who is not listed as an
implementer, from a directory outside every Git checkout that no other user can
read. The command line cannot give a grant.

These checks enforce access in the harness. A supplied submission or timing
record must come from a trusted evaluator because its digest only verifies
consistency. The public harness runs responders in process. A real
qualification needs the custodian's own machine and a sandbox worker (#12)
without a path to keys, reports, or held-out material outside the current case.
The public plan proposes 20 independently held cases per family, including
six justified refusals. The custodian and evaluator need separate roles,
frozen route/criteria digests, independently checked source locators, and an
approved leakage inventory before running. There is no private case or answer
file in the plan.

## Changing the scorer

The suite names the scorer's version and a digest of its code. After any change
every older suite is refused with `EVALUATION_SCORER_STALE`. Raise
`SCORER_VERSION` if a score can change, then rebuild the fixtures:

```bash
python tests/evaluation/bundles.py
```

## Limits

- Prose is not scored. A misleading sentence next to a correct value passes, so
  human review of the text stays necessary.
- A canary search finds exact text and a few encodings, not a paraphrase.
- The author of the scorer also wrote the public cases and keys. Nobody
  independent has reviewed them yet.
- Cases use only `evaluation.read`. Tools of other areas can be added to a case
  once those areas register them.
