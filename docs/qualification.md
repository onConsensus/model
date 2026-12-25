# Qualification

`oc.qualification` prepares an independent evaluation of the assistant and
checks what came back. It cannot qualify anything.
Refers to [#30](https://github.com/onConsensus/model/issues/30).

**Status: pending.** There is no frozen candidate, no private suite, no
custodian and no evaluator. No target has been measured.

## Try it

```bash
export PYTHONPATH=src FIXTURES=tests/fixtures/synthetic
```

```bash
python -m oc qualification readiness $FIXTURES/qualification/stale/release.json
```

```bash
python -m oc qualification handoff $FIXTURES/qualification/complete/release.json --suite $FIXTURES/evaluation/development
```

Both end with exit code 4, no decision. The first release has a check that
passed on an older revision and one that was skipped. The handoff is always
`PENDING_INDEPENDENT_QUALIFICATION`, whatever goes in.

## State on 2026-12-24

`readiness` over the branches published that day says `NOT_READY`, so nothing
can be frozen. All branches merge without a conflict, and the merged tree passes
its tests, lint and types. That shows that the parts fit, not that they answer
well.

Every planned issue has a published branch with passing checks. All of them have
known open defects, except recovery (#3), evaluation (#10) and operations (#27).

The author of this area arranged the review, with AI agents and adversarial
inputs. It is not independent and not complete. It found 17 defects in the
author's own four areas. They are fixed, and each has a test. The other defects
are described on the issue of their area, with a way to reproduce them. The most
serious ones let something pass that should not:

- a new claim revision drops open objections (#7);
- wrong quotations and numbers count as verified, and a formula can hide the
  rest of an article from the check (#21);
- too few clusters or a mixture of missing blocks still gives `SUPPORTED` (#15);
- a replay plan is `READY` with an unknown right, and a cut ledger is
  `completed` (#9);
- editing a model card widens what a qualified model may do (#19);
- "38%" passes against "38 runs" in the fact check (#23);
- a withdrawn edition can still be shown as live (#22);
- a partial correction makes a blocked answer usable again (#29);
- an embargo file that cannot be read counts as no embargo (#26);
- a decision is final under faults that the protocol cannot tolerate (#18);
- a bounded proof check supports a claim for every n (#17).

None of the published branches is merged. The review ledger also refuses the nine
decision types that #27, #30 and #31 need.

The nine types are `suite_custody`, `qualification_run`, `qualification_result`,
`supervised_use`, `generation_activation`, `generation_reinstatement`,
`operations_restart`, `policy_activation` and `investment_scope`. Until the
ledger accepts them, no such decision can be recorded, and everything that needs
one stays pending or stopped.

## Who does what

| Person | Does | Must not |
|---|---|---|
| Implementer | Builds, freezes, hands over | See a hidden case or key, hold the suite, run or sign the evaluation |
| Custodian | Writes or commissions the private suite, keeps keys and reserve, signs `suite_custody` | Be an implementer, publish or hint at a case |
| Release owner | Authorizes one run of one freeze with `qualification_run`; decides on `supervised_use` | Treat a proposal as a decision |
| Evaluator | Runs the harness, signs `qualification_result` for exactly that report | Be an implementer, change the candidate, return single cases |

The custodian and the evaluator may be the same person. Reviewers are named by
an opaque reference, never by name or address.

## Steps

1. **Readiness.** Every area has a published revision, its interfaces, and every
   required check completed with `success` on *that* revision. Skipped, neutral,
   cancelled, running and missing are all not passed. Someone other than the
   author has looked for defects, and none is open. The areas together cover
   every planned issue from #2 to #29.
2. **Freeze.** System, model, policy, index, environment, scorer, criteria, code
   and the sealed suite are fixed by digest. Changing one makes a new candidate.
3. **Custody.** The custodian states composition, reserve and earlier uses.
4. **Leak check.** `oc evaluate leaks` over qualification, reserve, development,
   retrieval and, if there is a model, training lineage. A comparison that left
   one out does not count as clean.
5. **Run.** After the owner's authorization, on the custodian's machine. The
   deterministic lookup runs on the same cases, and so with the same budgets.
6. **Review.** `review_candidate` gives a verdict.
7. **Decision.** The owner decides. This area has no code for it.

## Verdict

| Outcome | When |
|---|---|
| `BLOCKED` | Self-evaluation, leak, targets weaker than the programme's, changed candidate or suite, spent suite, no reserve, simulated result, case results disclosed, missing family, or one critical violation |
| `PENDING` | Any evidence or decision is missing, or a case could not be scored |
| `BELOW_CRITERIA` | Complete evidence that misses a target, or is no better than lookup |
| `PROPOSE_SUPERVISED_USE` | Everything else. It needs an owner decision and grants no qualification and no publication |

The verdict has rates by family with intervals, time and cost of both runs, and
the limitations a reader has to know. Zero observed critical errors in 120 cases
still allows a true rate of about 3%, so it always lists
`QUALIFICATION_ZERO_IS_NOT_NO_RISK`.

Targets may be stricter than `criteria_qualification.json`, but not weaker.
Lowering one takes a reviewed change of that file, not a freeze.

Reviewer corrections come from `oc operations`, because they need real reviews.

## The private suite

[suite_plan.json](../src/oc/qualification/suite_plan.json) is the proposed shape:

- 120 cases, 20 for each of the six families, 6 of the 20 refusals;
- a reserve of 10 per family for one retest, never opened during the first run;
- no shared study, source family, source file, template or ancestor with public
  cases, with the retrieval index or with training material;
- sources newer than anything the candidate was built from;
- keys checked by a second person before sealing;
- private repository comprehension and supervised coding in separate sets, since
  their targets (95% and 80%) are not family scores.

A suite is spent once any candidate has been scored on it. The custodian keeps
the failed cases and gives implementers only family and failure class.

## Limits

- The digests prove that documents belong together. They do not prove who made
  them. That rests on the review ledger (#6). The command line does not read one yet,
  so it can never get past `PENDING`.
- The list of implementers is a statement. Leaving someone off it is not
  detected.
- `check_runs` are taken as given. The evaluator should fetch them from the CI
  service instead of accepting a file.
- 20 cases per family are few. 16 of 20 is 80%, with an interval from 58% to
  92%. Whether the lower bound should decide is an **owner decision**.
- The tests use copies of the public cases as a "sealed" suite and an oracle
  that knows the answers. They test the gate and say nothing about an assistant.
