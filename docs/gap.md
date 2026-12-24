# Gap assessment

`oc.gap` finds the stage where failures start and compares repairs, least
expensive first. It trains nothing, buys nothing and uploads nothing.
Refers to [#31](https://github.com/onConsensus/model/issues/31).

## Current recommendation

**Keep local. No evidence justifies model adaptation or more compute.**
[#31](https://github.com/onConsensus/model/issues/31) stays pending.

| Needed before the question can be answered | State |
|---|---|
| Independent qualification (#30) | Not performed |
| Failures of the real assistant, by stage | None recorded |
| Measured baseline of the unmodified local model | None |
| Measured results of cheaper repairs | None |
| Permission to train on any source | Unknown, so not given |
| Value of a verified task, and a budget | Not set by the owner |

What to do first, in this order: run the complete system on the public cases,
run it again with the required evidence handed to it, repair the largest group
of failures, and measure again.

## Try it

```bash
export PYTHONPATH=src GAP=tests/fixtures/synthetic/gap
```

```bash
python -m oc gap analyse $GAP/observations.json
```

```bash
python -m oc gap memo $GAP/observations.json --plan $GAP/adaptation/plan.json --as-of 2026-01-20T12:00:00Z
```

`memo` always ends with exit code 4, because the owner decides. All numbers in
these files are invented. The files say `MEASURED` where the rules require it.

| Fixture | Shows |
|---|---|
| `retrieval` | A repeated retrieval fault leads to retrieval work |
| `zero_budget` | The same option is blocked, and the memo keeps local |
| `negative_case` | An additional task costs more than it is worth: stop |
| `adaptation` | Blocked: rights unknown, no baseline, cheaper repairs untried, not qualified |

## Where a failure starts

A failure belongs to the first of these stages that failed:

review design → execution → missing source → eligibility → stale revision →
parsing → tool selection → retrieval → reasoning

If a stage before the first fault was not examined, the failure is
`unattributed`, and `unknown_stages` says what to examine. It is **never**
assigned to reasoning by default.

Reasoning can only be judged by a second run in which the system was handed the
right evidence. `oc gap observe <suite> <submission> --given <submission>`
derives the stages from two such runs on a public suite. Without the second run
the 25 failures of the lookup baseline are all unattributed.
The same holds for a case in which the second run broke off or did not read the
required evidence. The first run is refused as the second one.

A group counts as repeated if it comes from at least two studies. Variants of
one case are not a repetition.

## Held-out cases

Observations from the `qualification` or `reserve` split are refused with
`GAP_HELD_OUT`. Choosing a repair by looking at them would spend the suite.

## Comparing repairs

| Repair | For |
|---|---|
| `rights_review`, `review_repair`, `source_work`, `parser_repair` | Eligibility, review design, missing or stale sources, parsing |
| `retrieval_improvement` | Retrieval |
| `workflow_change` | Tool selection, execution, reasoning |
| `runtime_upgrade` | Execution, reasoning |
| `model_adaptation` | Reasoning only |

Both sides of a comparison have to run on the same tasks. The memo shows the
cost of each additional verified task at the observed gain and at the low end of
the gain. An option is `AVAILABLE` only if it repairs a repeated, measured group
of failures, has permission for every use, fits the budget and pays even at the
low end. It also needs counterevidence and a person who owns the rollback.

- Missing evidence makes an option `PENDING`.
- Unknown rights, a missing baseline, an untried cheaper repair or a missing
  qualification make adaptation `BLOCKED`.
- Permission for one use never covers another.

Every memo offers keeping local, private sanitized storage and stopping. Private
storage needs a check that the stored files have no restricted content, and
separate permission to store and to transfer. It is never recommended on its
own.

`approved_option` returns an option only for an unexpired decision of the
release owner about exactly this memo.

## Limits

- The order of the stages is a rule, not a proof of cause. Repairing the first
  fault can reveal a later one.
- The low end of the gain uses two separate intervals, which is stricter than a
  paired test.
- Stages, costs, rights and counterevidence are taken as given. The memo checks
  that they are complete, not that they are true.
- A comparison that was run on held-out cases is not detected if the plan does
  not say so.
