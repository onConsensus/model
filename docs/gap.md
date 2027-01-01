# Residual-gap analysis and specialization programme

Keep the current system local while independent qualification and a measured
baseline are pending. The tooling prepares a decision memo from public
development or approved operations evidence. The checked-in results model
possible decisions with invented inputs. [Issue #31](https://github.com/onConsensus/model/issues/31)

## Offline workflow

```bash
export PYTHONPATH=src GAP=tests/fixtures/synthetic/gap
python -m oc gap analyse "$GAP/observations.json"
python -m oc gap compare "$GAP/retrieval/comparison.json"
python -m oc gap memo "$GAP/observations.json" --plan "$GAP/retrieval/plan.json" \
  --as-of 2026-01-20T12:00:00Z
```

`observe <suite> <submission> --given <submission>` scores an existing public
development submission with the #10 scorer. It checks the public manifest before
opening case or key files. Use the same frozen system with a second recorded
submission that received the required permitted evidence to investigate
reasoning. The two submissions must have distinct digests. A missing, unusable
or materially incomplete second submission leaves reasoning unattributed.
Existing reports must bind the same submission and complete case inventory.

`compare <comparison.json>` summarizes a sealed paired comparison. Each arm
commits to a report, system, cohort and conditions. The plan must bind the
baseline to the same observations and reject held-out or mismatched comparisons.
A memo returns exit 4 because owner decisions remain separate.

| Synthetic fixture | Expected decision |
|---|---|
| `retrieval` | Propose retrieval work, with local-only, private sanitized storage and stop alternatives visible |
| `zero_budget` | Keep local when the proposed option would require cash |
| `negative_case` | Stop the proposed investment when even the observed gain costs more than its assigned value |
| `adaptation` | Keep local with adaptation blocked by missing baseline, rights and independent qualification |

## Failure taxonomy

Use the first fault supported by evidence. An earlier unknown stage leaves the
case unattributed. Group variants from one study when assessing repetition.
The stage order diagnoses where to investigate and leaves later causes open.

| Observed failure | First repair to measure |
|---|---|
| Review design or failed execution | Check the rubric, key or run receipt and recover the workflow |
| Missing knowledge, ineligible sources or stale revisions | Inventory permitted primary sources, fix rights or revision selection, and add versioned knowledge |
| Parsing or units lost at ingest | Repair parsing and add unit and revision invariants |
| Tool misuse or wrong tool selection | Review tool routing and validate deterministic contracts |
| Relevant permitted evidence absent from context | Repair retrieval, ranking or evidence assembly |
| Unreliable citations | Verify source and locator support with #21 and route to deterministic citation checks |
| Incomplete verification or unsupported assurance | Add deterministic checks, preserve assumptions and evidence limits, and require review where needed |
| Incorrect reasoning after evidence is present | Test decomposition, typed computation, model routing and grounded inference before considering adaptation |

The development scorer provides evidence about its declared outputs. It cannot
establish an internal cause or the correctness of unrestricted prose. Keep
unknowns visible and repeat diagnosis after each repair.

## Prospective comparisons

1. **Freeze the local baseline.** Pin the model card, weights, tokenizer, chat
   template, quantization, runtime, policy, retrieval index, tool contracts,
   prompt version and scorer. Record the approved evidence, context limits,
   per-task time/token/tool budgets and hardware. Reuse the #28 runtime receipts
   and the #27 operational metrics.
2. **Measure retrieval and deterministic tools first.** On the same public
   development cases, compare exact lookup with version-aware ranking and a
   verification-first workflow. Use a matched run with the evidence supplied
   to distinguish assembly problems from residual reasoning. Keep an
   inconclusive or null result with the same prominence as a gain.
3. **Compare foundation and specialist configurations.** Under the same
   evidence and resource conditions, compare a frozen local foundation model,
   the same model with narrow specialist routes and typed tools, and a
   retrieval-grounded workflow. Preregister the contrasts and a minimum
   useful effect, block comparisons by study and domain, and record every
   refusal, timeout, retry and reviewer correction. Hold the rubric and
   verification process constant. Schedule sequential experiments only with
   an approved stopping rule.
4. **Consider additional compute or changed weights after qualification.**
   The control arm remains the best approved no-adaptation configuration.
   Use the same cohorts and controls to compare a runtime change, an allowed
   adapter or a distilled candidate. Measure regressions by discipline,
   confidentiality, unsupported assurance, citation fidelity and justified
   abstention. Keep the #30 suite and reserve under independent custody for
   qualification. Design and tune on separately approved development data.

Candidate task domains include defensive cryptographic API conformance and
migration, consensus quorum and fault assumptions, governance process and source
authority, mathematical derivations with stated premises, finite formal
verification, and scientific software reproducibility. Use synthetic
conformance tests, bounded tools and primary evidence. Set sample sizes from
the smallest effect worth detecting and the number of independent studies.
Use a study-blocked interval or bootstrap for decisions involving correlated
cases. State how repeated comparisons and subgroup uncertainty are handled
before the experiment.

## Quality, capacity and incremental cost

Record the paired counts for both verified, candidate-only verified,
baseline-only verified, and neither verified. Include failed and unscorable
cases in the denominator. The point gain is candidate-only minus baseline-only
verified tasks divided by the attempted cohort size. The memo uses the lower
Wilson limit for candidate-only wins minus the upper limit for baseline-only
wins. This conservative approximate bound assumes independent pairs and needs
cluster-aware confirmation when studies repeat.

Record supported citations and total applicable citations, critical failures,
p95 latency and peak memory for both arms. A proposal needs complete comparable
evidence and a positive gain. An observed citation regression or any candidate
critical failure blocks the option. Runtime improvements also require a
measured improvement in time or peak memory with neither measure worsening.
Benchmark throughput, cold starts, energy, context size, queue delay and
reviewer time in the prospective experiment. Treat missing data as unknown.

Incremental cost is one-time cash plus recurring cash over the same horizon
plus staff time. Divide it by projected additional verified tasks, using the
measured gain and the conservative gain bound separately. The budget limits cash
while cost-effectiveness includes time. The owner supplies task volume and
value per additional verified task. Record uncertainty about deployment
volume, and use an explicit stop condition when the observed benefit cannot
cover cost. A faster kernel alone cannot justify a higher investment.

## Prospective implementation architecture

| Component | Proposal and evidence required |
|---|---|
| Python | Python 3.12 orchestrates immutable run plans, side-by-side evaluation, versioned data manifests, review receipts and local measurement. Freeze interpreter, packages and native runtime. |
| PyTorch and JAX | Use one pinned reference framework when a future experiment is authorized. Treat a JAX/XLA or PyTorch compile path as a controlled runtime arm. Record compile time, numerical tolerances, device placement and reproducibility across restarts. |
| Rust and GPU | Profile the reference pipeline first. Consider Rust for verified parsing, streaming and typed I/O, with a narrow FFI contract and deterministic golden comparisons. Use vetted native GPU kernels for the backend and check parity, out-of-memory behavior and guardrails. |
| Capacity | Estimate weight, gradients, optimizer state, activation, workspace and cache memory separately. A raw weight estimate is parameter count times storage bytes per parameter. Include device capability, quantization overhead, sequence length, batch size and memory headroom. Compare estimates with approved local profiles before considering procurement. |
| Supervised fine-tuning | Treat full-weight updates as a separate high-cost arm only after lower-cost repairs are measured. Freeze objective, examples, base weights and training split before any approval. Evaluate catastrophic forgetting and citation and refusal behavior. |
| LoRA and QLoRA | LoRA keeps base weights frozen and learns low-rank updates. QLoRA uses a quantized frozen base and trainable adapters. Compare against the same base checkpoint, compare rank and target layers under a fixed search budget, and measure quantization error and memory. Record exact tokenizer and adapter/base compatibility and preserve the original base for rollback. |
| Distillation and synthetic data | Consider a teacher-output arm only under explicit rights to generate, store, reuse for training and transfer where relevant. Require exact teacher revision, prompt manifest, provenance, independent correctness checks, contamination screening and diversity by study. Test whether gains survive replacing the teacher labels with independently verified targets. |

[LoRA](https://arxiv.org/abs/2106.09685) · [QLoRA](https://arxiv.org/abs/2305.14314) · [Distilling the Knowledge in a Neural Network](https://arxiv.org/abs/1503.02531)

## Governance, alternatives and rollback

- **Keep local.** Use permitted read-only sources, deterministic tools and the
  last approved runtime. Re-evaluate only on a documented residual gap.
- **Private sanitized storage.** Consider only approved derived material with
  a sanitized artifact digest, separate storage and transfer permissions, an
  exact retention policy, access controls, an audit trail and a revocation and
  deletion test. Keep sealed evaluation keys, unpublished evidence and
  credentials on their authorized custodial systems.
- **Stop or defer adaptation.** Maintain the approved baseline or stop the
  proposed investment when economics, safety or evidence rule it out.

Future datasets need an immutable versioned manifest recording artifact SHA-256,
origin, acquisition time, allowed uses, policy and permission receipts per
source, transforms, licence obligations and retention. Use independent manifest
and digest checks, near-duplicate and source-lineage audits, temporal splits
and a quarantine for unknown rights or possible leakage. Repeated variants
count as one study for diagnosis. A rights amendment expires the affected plan.
Adaptation requires positive training rights, measured cheaper alternatives and
the aggregate #30 freeze, run and verdict with independent result approval and
separate supervised-use approval. The #6 ledger on main still needs the
applicable decision types.

Keep versioned, isolated candidate artifacts and a pinned rollback revision
with an owner and regression protocol. Review every proposed scope against
rights, expiry and the qualification baseline. `scope_subject` binds the exact
memo and chosen option. `recorded_scope` links the owner's decision and records
the narrower expiry and rollback responsibility. It provides a review receipt
for a human process. Future execution must recheck rights, current approvals
and the rollback artifact. Exercise restoration and the stop criteria before
considering rollout.

## Verification and limits

```bash
python -m unittest discover -s tests/gap -t tests
```

The gap tool validates metadata consistency and summarizes supplied evidence.
The evaluator and source authorities remain responsible for truthful inventory,
equivalent run conditions, reviewer independence and lawful use. The private
Drive references were unavailable. The website publication gate and owner
review instructions were read at revision
`407419843836b239379ecd340e358ed49fcc5aee`. No current measurements establish a
case for adaptation, hosted storage or capacity expansion.

## Specialization research programme

`oc gap roadmap` ranks repeated failure stages by distinct study lineage, then
by failures. It recommends a single controlled change for each stage and lists
architectures worth comparing where appropriate. A missing authorized source is
a knowledge-coverage gap. Failure to return an available, eligible revision is
a retrieval gap. An unsupported mathematical result, invalid tool receipt,
unauthorized tool action, omitted assumption, or missed contradiction is a
recorded symptom. The earliest verified failure still determines attribution.
For example, unsupported arithmetic after a failed lookup receives a retrieval
control first. A mathematical correctness conclusion requires a separately
checked derivation, exact computation, or a scoped formal checker receipt.

1. Start with redacted public-development or permitted operational receipts.
   Group by lineage and review the earliest unknown stage. Record recurrence,
   impact, a negative control and a proposed repair under the analysis digest.
2. Freeze one primary paired contrast on an untouched, permitted development
   cohort. Bind systems, source and index snapshots, policies, scorer, task
   inventory, tools, retry rules, time and resource limits in the conditions
   record. Hold every unrelated setting fixed. Assign every case, including
   expected abstentions, to one study block. Keep source variants, translations,
   templates and related cases in the same leakage group.
3. Rerun a baseline on that cohort when authorized. Preserve failed, unsafe,
   unscorable and missing pairs. Assess overall results and inspect family,
   difficulty and abstention summaries from evaluation before review. Small
   development suites can exercise the pipeline. Evidence for deployment
   requires separate independent qualification and a human scope decision.
4. Record the selected repair or reason for retaining the current local system,
   the responsible owner, expiration, regression controls and rollback digest.
   Recheck after each change against a new frozen control cohort. Preserve every
   prior comparison, including negative outcomes. A change to sources, rights,
   scoring or the candidate invalidates the corresponding evidence binding.

| Stage | Controlled comparison | Advance when |
| --- | --- | --- |
| Source coverage and retrieval | Frozen local system vs a change to authorized source coverage, lexical ranking, or hybrid retrieval. Change one component per contrast. | Exact-source recall and support improve on a fixed locator inventory. Rights and abstention checks pass. |
| Deterministic tools and neuro-symbolic workflow | Exact lookup, computation or bounded checking against frozen foundation inference and inference with the same evidence plus typed tool receipts. | Verified outcomes improve for the target gap. Keep checker bounds, premises and proof obligations visible. |
| Specialist routing | Frozen general route vs one approved specialist; then compare a fixed hard router, a measured mixture-of-experts configuration, or an optional ensemble under matched resource ceilings. | Compare routing errors, verified outcomes, p95 and reviewer effort by family. Correlated errors and shared evidence stay visible. Agreement supplies no independent verification. |
| Supervised adaptation | Only after #30 and a separate owner decision. Compare unchanged weights, SFT and a single low-rank alternative with fixed exact inputs and equal evaluation conditions. | Residual gaps persist after cheaper repairs, rights and provenance are attested, and the per-family and assurance gates below pass. |
| Distillation and curriculum | Compare the permitted teacher baseline, student without distillation, then distillation with a rights-checked fixed teacher and witnessed outputs. Compare fixed data versus curriculum ordering as a separate contrast. | The student preserves grounded abstention and citation support, especially under shifted premises. Reviewer effort and local resource use justify the change. |
| Compression and local capacity | Compare one candidate artifact at a time against the same reviewed reference. Test quantized weights, KV precision, compression and batching separately before combining. | Report effect on competence and memory or latency under the same context and output budgets. Preserve rollback and stop if a safety or provenance control regresses. |

### Study-blocked assessment

```bash
fixtures=tests/fixtures/synthetic/gap
oc gap roadmap "$fixtures/observations.json"
oc gap trial "$fixtures/research/protocol.json" "$fixtures/research/trial.json"
```

The trial verifies exact study membership, case uniqueness, matching systems,
cohort and conditions, ordered timestamps, and reconciliation with paired
aggregate counts. The fixture has 24 pairs across six invented studies.
Its simulated option verifies 18 additional tasks, a gain of 750,000 ppm.
The two-sided exact sign test on six positive, zero negative studies gives
31,250 ppm. The CLI returns `NO_DECISION` for simulated evidence. The test
conditions on non-tied studies, assumes independent study directions and a
50:50 direction under the null. The case-weighted gain is a descriptive effect.
The existing aggregate `oc gap compare` bound depends on independent cases.
Use neither statistic to infer improvement across dependent studies. A single
study contributes one direction however large it is. A missing pair suppresses
gain and significance reporting. Register one primary contrast per protocol.
For a family of contrasts, freeze a correction such as Holm before seeing
results. Report effect size, counts, ties, uncertainty, negative and incomplete
findings, and the corresponding family and difficulty slices.

A positive measured assessment only requests comparison review. Both arms
must meet the recorded cohort constraints and have zero observed critical
errors. Citation precision requires a known denominator, meets the protocol
floor and cannot regress against baseline. Freeze minimum material gain,
minimum study count, p95 and peak-memory ceilings for each trial. Before an
adaptation decision, require #30's independently held set of at least 120
cases, at least 80% correctness in each task family, at least 95% supported
citations where applicable, zero observed critical errors, and independent
review of justified abstentions. A small public trial can show a directional improvement while
still failing those gates. Reserve a paired negative control for limited or
withdrawn evidence, and a budget stop if the estimated cost per additional
verified task is unknown or exceeds the approved ceiling. Continue to use the
existing memo for cost, rights, keep-local, sanitized private storage, stop,
expiry and rollback decisions.

Digests bind supplied content. Preregistration time, arm configuration,
study independence, measured resource usage and source eligibility need
separate custody records. The CLI neither verifies that a run happened nor
dispatches one. The memo checks the entire installed #30 receipt and requires
a temporally valid verifier decision and a distinct owner decision. Production
use still depends on a trusted registry and an exact, current qualification
freeze; this module handles no sealed cases.

### Prospective data and local runtime contracts

- Keep corpus specifications as metadata until a data custodian approves each
  purpose. A record needs an immutable source revision and span digest, study
  and ancestor IDs, owner and license, separate allow decisions for access,
  retention, transformation, local retrieval and training, and explicit
  expiry, revocation and correction links. A synthetic example needs the exact
  teacher, generation protocol, transformation and any reused premises. Teacher
  inputs, derivative outputs and downstream use each need their own authority.
  Unknown or expired rights block admission. A new withdrawal must propagate
  through caches, proposed manifests and future rollback checks.
- Common task fields should include task family, difficulty, typed assumptions,
  permitted tools, requested evidence, scope, expected behavior and independent
  review status. Mathematical items add domains, units and exact result or
  checker evidence. Defensive cryptographic items use public, revisioned
  interoperability vectors or vetted-library conformance and state the
  supported API and threat boundaries. Consensus items record membership, fault
  and timing assumptions plus bounded traces. Governance items define rules,
  electorate, tie-breaking and outcome assumptions. Progress from explicit
  single checks to several dependencies, conflicting evidence, changed
  assumptions and justified abstention. Use explicit lineage splits.
  Custodians control equivalence and near-duplicate checks against reserve
  cohorts without exposing answers to developers.
- Python owns manifest validation, orchestration, evaluation and selection.
  A prospective PyTorch baseline records base and tokenizer digests, seeds,
  optimizer, replay settings, dependency locks and attention and precision
  choices. Compare LoRA ranks, target modules and scaling under a fixed base;
  QLoRA additionally freezes quantizer, compute dtype, backend and path to
  reconstruct the adapter plus exact base. Hold the corpus, step or token
  budget and evaluation conditions fixed. Evaluate JAX on an equivalent small
  workload only if reproducing outputs and revision-specific measurements
  warrants a second execution stack. Isolate native Rust verification or
  ingestion behind the same contracts and require a profiler-supported need.
- Local CPU, Apple Metal and NVIDIA CUDA profiles must record runtime,
  driver/library revisions, quantization format, context (4K/16K/32K),
  parallel sessions and exact artifacts. Measure cold start, time to first
  token, median and p95 end-to-end latency, throughput, peak host and device
  memory (including KV cache), failures, energy or cost where available, and
  reviewer minutes. Preserve verifier and citation results under chunking,
  conversion or quantization. Compare using identical contexts, tool rules,
  output limits and approved budgets. Unknown capacity blocks scheduling
  decisions. Additional hardware and hosted services need separate approval.

Implementation backlog for the next gates is tracked in
[#96](https://github.com/onConsensus/model/issues/96) for paired routing and
verification, [#97](https://github.com/onConsensus/model/issues/97) for dataset
admission, and [#98](https://github.com/onConsensus/model/issues/98) for
workstation trial specifications. The private Drive roadmap and storage
proposal were unavailable to this implementation. The scope and fixtures
derive from issue #31 and the pinned read-only website inputs.

### Reproduce the offline assessment benchmark

Run from the checkout with Python 3.12. This measures only parsing-independent
assessment, contract validation and digest generation. Fixture creation and
warmup are outside the timer. Measure traced Python allocations separately
from time. Repeat on the same host when comparing changes.

```bash
PYTHONPATH=src:tests python - <<'PY'
from time import perf_counter_ns
from tracemalloc import get_traced_memory, start, stop

from gap.bundles import documents
from oc.gap.research import assess_trial

for studies, cases_per_study in ((6, 4), (256, 16)):
    inputs = documents(studies, per_study=cases_per_study)
    expected = assess_trial(*inputs)["trial_report_digest"]
    timings_ms = []
    for _ in range(20):
        begin = perf_counter_ns()
        assert assess_trial(*inputs)["trial_report_digest"] == expected
        timings_ms.append((perf_counter_ns() - begin) / 1e6)
    timings_ms.sort()
    start()
    assess_trial(*inputs)
    _, peak_bytes = get_traced_memory()
    stop()
    print(studies * cases_per_study, studies,
          (timings_ms[9] + timings_ms[10]) / 2, timings_ms[18], peak_bytes)
PY
```

| Synthetic pairs | Studies | Median ms | p95 ms | Peak traced bytes |
| --- | --- | --- | --- | --- |
| 24 | 6 | 1.41 | 2.10 | 13,799 |
| 4,096 | 256 | 118.00 | 150.62 | 1,736,823 |

Measured in the Linux x86-64 development workspace with Python 3.12.14.
These values describe the offline validation component and provide no inference
or hardware capacity measurement.
