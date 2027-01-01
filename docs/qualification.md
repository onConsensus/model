# Qualification

`oc.qualification` prepares an independent evaluation, checks the evidence
returned by its evaluator and can propose supervised use for an owner decision.
The current inputs are public synthetic fixtures. A private suite, appointed
custodian, independent evaluator and owner authorization are still required.
[Issue #30](https://github.com/onConsensus/model/issues/30)

## Readiness and handoff

```bash
export PYTHONPATH=src
fixtures=tests/fixtures/synthetic
python -m oc qualification readiness "$fixtures/qualification/stale/release.json"
python -m oc qualification handoff "$fixtures/qualification/complete/release.json" \
  --suite "$fixtures/evaluation/development"
```

The stale release returns exit 4 with `NOT_READY`. One check passed at another
revision and one was skipped. The handoff returns exit 4 with
`PENDING_INDEPENDENT_QUALIFICATION`. It lists required evidence, outstanding
decisions and limitations. The command accepts only the public development
manifest. It uses its digest to identify the public development inputs.

Readiness covers issues #2–#29. Every required CI check must have concluded with
success on the exact area revision. Interface coverage and completed defect
review are required too. CI metadata and implementer identity lists come from
the release record. Confirm them against the authoritative sources before
freezing a real candidate.

## Freeze and authorize

The custodian prepares a `conditions` document for the two routes. It binds the
suite, source snapshot, policy, environment, index and scorer. It also declares
the common tools, clock and resource ceilings. Seal a `protocol` with that
document, the deterministic baseline system digest and the exact artifact and
lineage digests for development, retrieval, training where applicable,
qualification and reserve.

```bash
python -m oc qualification freeze "$release" --candidate-id "$candidate" \
  --frozen-on "$frozen_on" --components "$components" \
  --sealed-suite-digest "$sealed_suite_digest" --implementer "$implementer"
```

Repeat `--implementer` for everyone who built or tuned the system. Put the
protocol digest in the `protocol` member of the components document. The freeze
commits to model, system, code, evaluation, policy, index and environment
revisions. Any change to those components or to the protocol requires a new
freeze. Existing freezes without a protocol can be inspected and leave the
preflight pending.

The custodian uses `check_inventory` on authorized lineage metadata. It calls
the #10 audit for overlap in source revisions, families, studies, ancestors,
templates and content. The audit checks the qualification and reserve splits
against the declared development, training and retrieval inventories and
returns counts and reason codes. The manifests stay with the custodian.
A missing inventory, weakened duplicate threshold, stale lineage digest,
contamination or spent suite prevents preflight from passing.

The evaluator must call `require_run_authorization` before opening cases. The
preflight checks custody, family and task-type coverage, reserve size, the
frozen protocol, contamination and a release owner's exact freeze approval.
An evaluator or custodian serving in that role cannot authorize their own run.
The custodian must track single use and reserve consumption independently.

| Role | Decision and scope |
|---|---|
| Implementers | Prepare the public development evidence and candidate freeze |
| Custodian | Record `suite_custody` for the exact custody document |
| Release owner | Record `qualification_run` for the exact freeze before either route starts |
| Independent evaluator | Record `qualification_result` for the exact completed run receipt |
| Release owner | Decide `supervised_use` separately after reviewing the proposal and limitations |

The #6 review ledger on the base revision does not yet support these decision
types. The CLI has no positive authority source and continues to return exit 4
for review. Tests inject a synthetic registry. Production use requires an
authorized registry with verified identity, consent and conflict checks.

## Independent comparison and private failed cases

The independent evaluator holds the sealed data and runs deterministic lookup
and the specialist route on the same cases under the frozen criteria and
conditions. The `run` receipt binds the freeze, custody, contamination audit,
both aggregate reports, each observed conditions digest and each route's case
coverage. It records run start and finish times. Approval of a candidate report
alone leaves the comparative result pending.

Use #10's aggregate reports across the developer boundary. Where a route misses
a case, `archive_failures` can preserve its non-passing scored rows in an
evaluator-controlled directory with mode 0700 outside Git. It returns a file
digest for the comparative receipt and keeps the archive local. The evaluator's
storage, process isolation and human oversight enforce who can see private
inputs. The qualification CLI exposes no route that opens answer keys or runs
a model.

The optional reviewer correction measure cites an #27 aggregate summary digest
and carries its numerator, denominator and interval. The evaluator's result
decision covers this link. Keep it unknown while reviewer evidence is missing.

## Gates and interpretation

| Verdict | Meaning |
|---|---|
| `BLOCKED` | Integrity failed, such as leakage, mismatched conditions, malformed counts or a critical error |
| `PENDING` | Evidence or approval is missing, or a required case or check is unscorable |
| `BELOW_CRITERIA` | Complete evidence misses a threshold or lacks a gain over deterministic lookup |
| `PROPOSE_SUPERVISED_USE` | The report passes the software gates and awaits an owner decision |

The programme floor is 120 sealed cases, at least 20 for each of the six task
families, at least 80% correct per family, at least 95% supported citations where
measurable, and zero observed critical errors. The pre-existing criteria also
check answerable cases, refusal mix and unsupported assertions. Aggregate
validation reconciles counts and Wilson intervals across families for both
routes. Missing or unscorable runs stay pending. Critical categories such as
fabricated citations, unauthorized actions and restricted disclosure block
promotion even when other scores are high.

Report answer correctness, justified abstention, unsupported claims, fabricated
citations, source fidelity, assumption preservation and evidence completeness
separately. Wilson intervals describe the scored sample and can be too narrow
when cases share a lineage. Sixteen of twenty cases is 80%, with an interval of
roughly 58% to 92%. Zero observed failures in 120 cases still leaves uncertainty.
The owner must decide how confidence intervals inform use. Repository
comprehension and supervised coding targets need their own held-out evaluations.

## Evidence and outstanding prerequisites

```bash
python -m unittest discover -s tests/qualification -t tests
```

Tests use invented lineage manifests, public-derived cases and synthetic
decision receipts. They verify control behavior, including stale revisions,
changed conditions, hidden failure counts and absent authority. They provide no
measurement of a candidate's scientific competence.

Readiness still depends on the reviewed releases for #16, #17, #18, #22, #23,
#24, #25, #27, #28 and #29. The review ledger update, appointments, actual suite
and unused reserve, and owner's run authorization remain prerequisites.
Metadata checks establish consistency within the supplied records. Omitted
training history, undocumented relationships, evaluator-process isolation,
model behavior and correctness of unstructured prose need independent evidence.
The private Drive references were unavailable. The website completion register
and standards were read at revision `407419843836b239379ecd340e358ed49fcc5aee`.

## Exact execution evidence and reassessment

Freeze `components.source_snapshot` alongside the existing model, system,
policy, index, evaluator environment and scorer digests. The evaluator's
current components must name the same snapshot. The preflight also rebuilds
readiness from the supplied release record and checks that it matches the
freeze. Confirm that record against the authoritative CI and release sources.

A protocol names an `evaluator_spec` digest. The specification commits the
evaluator image, platform, architecture, runtime, dependency lock, scoring
harness, isolation and determinism profiles, network mode, and thread limit.
The protocol still binds the clock, tools and equal budget ceilings. The
content-addressed specification is an expected environment. Confirm its
execution and isolation with independent evidence, even when every digest
matches.

The custodian can call `build_profile(protocol, lineages, classifications)`
in `oc.qualification.profile` with approved metadata and no answer files. It
runs the existing overlap audit and checks that each held-out roster is
classified exactly once. The released profile contains only aggregate family,
task-type and difficulty counts, and commitments to the roster, protocol and
audit. The frozen protocol and custody must agree on both cohorts. Each
scored family needs some foundational, applied and multistep tasks. The labels
describe direct checks, bounded application and reasoning across multiple
dependencies respectively. An independent evaluator still verifies whether
the labels accurately describe the cases. Reserve coverage is checked per
family. The programme's six families and existing performance thresholds
remain authoritative.

The evaluator's run receipt names the same scored roster, source snapshot
and evaluator specification for both routes. It binds a private metering
receipt digest, measured per-case maxima, and observed tools for each lane.
The gate compares ceilings and checks aggregate resource totals against
those maxima. It also checks that predeclared metric denominators agree
across comparable routes. Counts that depend on the response, such as the
number of generated citations, may differ. The metering evidence and the
case-to-response join stay with the evaluator. The gate checks the
independently attested commitments and arithmetic.

Paired comparisons use a four-cell contingency table for each family.
Candidate and baseline margins must match the two aggregate reports. The
report shows the difference in correctness and the exact two-sided McNemar
probability when the recorded cases can be treated as independent and the
discordant count is within the implemented bound. Related lineages suppress
that probability. Existing Wilson intervals remain available for the
marginal rates. Neither measure establishes equivalence or zero risk.

```bash
PYTHONPATH=src python -m oc qualification reassess "$freeze" \
  --current-components "$current_components" --protocol "$protocol" \
  --evaluator-spec "$evaluator_spec" --previous-run "$previous_run" \
  --as-of "$review_cutoff"
```

A changed source, policy or other frozen component opens a regression review
across the six families. The evaluator specification has a review horizon
and a maximum age for a completed run. Either can expire an otherwise
consistent candidate. Reassessment produces a fresh-freeze and fresh-split
requirement when stale. It makes no split selection and grants no run or
publication authority. Omit an unavailable run receipt to check the
component snapshot and spec horizon. Actual result age must still be
verified before use. Older snapshots can be inspected but remain pending
without the updated execution evidence.

The release readiness matrix records implementation separately from exact
successful tests. The review report adds coverage and independent evaluation
status by family, along with the applicable correctness criterion. These
columns leave human approval pending. A real custodian, independent evaluator
and separate owner decision remain necessary. The current review ledger
cannot supply the required qualification decisions.

## Software preparation benchmark

```bash
PYTHONPATH=src:tests python -m qualification.benchmark --repeats 25
```

The benchmark rebuilds a public handoff and a synthetic profile over 120
invented scored-roster entries and 60 invented reserve-roster entries. It
checks output equality on every repetition, without opening case prompts
or keys. Timings cover metadata processing only.
