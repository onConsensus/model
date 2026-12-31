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
