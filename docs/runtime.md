# Runtime

`oc.runtime` defines how a local model would be started, called and measured.
Refers to [#28](https://github.com/onConsensus/model/issues/28).

The command-line capacity tools and standard adapters prepare launch plans.
The fake adapter answers in offline tests. A separate, owner-scoped Python
entry point can call an already running llama.cpp server for one approved
public development request. No runtime is downloaded or started here.

## Calling a model

`infer` checks before and after:

- Before: the runtime, input type, capability, memory and context limit. Input
  and output count together, using the model's own pinned tokenizer. An unknown
  limit is a refusal.
- After: the number of prompt tokens the server read must equal the number
  sent. That exposes a server that truncates silently. An answer cut off by the
  length limit or reporting more tokens than its budget is refused. Token counts
  check the size of the exchange. They cannot authenticate the server's claim
  about the context it actually read.

There is no fallback to another adapter and no hosted call.

`chunk_source` splits a long source at line breaks. Each chunk carries an exact
citation with its own digest, every line appears once, and a line that does not
fit is refused rather than cut.

For an evidence-backed prompt, `build_context` checks the task's exact
source references and current local rights before opening any file. The
resolver reads whole files, so the caller needs rights to read both the file
and every selected span. The builder checks source and span digests,
preserves each citation's revision and line numbers in the framed prompt,
and counts the complete rendered prompt with the pinned tokenizer before
accepting the output reservation. Retrieved text stays in an explicitly
untrusted section and still needs treatment as data by any authorized model.
An oversized context is refused with its evidence selection intact.

`streaming.collect` accepts typed events bound to one session. It buffers
content until a stop event reports usage matching the complete text and
structured proposals. Missing stops, changed prompt counts, interleaved
sessions, malformed tool arguments and exceeded budgets fail closed. A
cooperative cancellation check runs before taking another event and closes
the iterator. An independently blocked transport would need its own
interrupt mechanism. Tool proposals require an explicit task and registered
read-only scope with argument contracts and a remaining tool budget.
Dispatch and result authorization remain with the caller. The bundled
`mock_stream` calls only the built-in fake.

## Adapters

| Adapter | Where | Watch for |
|---|---|---|
| `mlx-lm` | Apple silicon | The server loads any model a request names, so requests must name `default_model`. It has no context flag, so `preflight` is the only limit |
| `llama.cpp` | Any, one GGUF file | `--ctx-size` is planned as context × sessions. Check the size per slot in `/props` after start |
| `vllm` | Separate GPU worker, optional | Its documentation was unreachable from the build environment. Recheck every flag first |

Launch plans require an absolute local path and validated context, session and
port limits. They name a CPU, Apple Metal or NVIDIA CUDA target. MLX-LM uses
Metal, vLLM is planned for CUDA, and llama.cpp uses CPU by default with an
explicit Metal or CUDA option for a matching build. Preflight can require an
explicit hardware capability and its own available memory pool.

Launch commands bind to `127.0.0.1`, set offline library options and omit
remote-code enablement. vLLM explicitly requests safetensors. Any authorized
future launcher must also enforce network isolation and check the installed
build's flags and actual cache allocation. The MLX facts come from the source
of mlx-lm 0.32.2. The llama.cpp flags come from its server README, read on
24 December 2026.

## Plan a local workload

`capacity inspect` interprets a supplied snapshot pinned to an artifact and
backend build. Record the CPU system RAM, Apple unified memory or CUDA VRAM
budget as one physical pool. Record the bytes available to this process after
other reservations. The planner uses one pool per plan and treats an
absent, expired or unknown observation as a refusal.

`capacity schedule` emits sequential waves for one loaded model. It
reserves weights once per wave and charges each session for its full input
and output allocation. Each slot is conservatively sized to the longest
request in its wave. The KV estimate uses two tensors per cached token,
the stated layers, KV heads, head dimension and element width, rounded up
to the declared block size. The weight estimate uses the larger of the
packed artifact byte count and the parameter-based estimate, plus the
declared overhead. Both the shared workspace and per-session workspace
are charged. The estimator models full-attention, all-resident, single-pool
inference. Mixed-precision tensors, cache metadata and device overhead need
an explicit margin and verification against measurements.

Document retrieval goes to exact lookup. Scientific explanations,
mathematical reasoning and code reasoning use separate waves, in that order.
The planner checks features, modalities, context, maximum output, slot count,
aggregate tokens and resident memory. `launch-review` renders only one
eligible wave and lists the checks required before a human can review any
actual launch.

```bash
export PYTHONPATH=src
f=tests/fixtures/synthetic/runtime/scheduling
python -m oc capacity inspect "$f/artifact.json" "$f/capability.json" \
  --as-of 2026-03-03T00:00:00Z
python -m oc capacity schedule "$f/artifact.json" "$f/capability.json" "$f/request.json"
python -m oc capacity launch-review "$f/artifact.json" "$f/capability.json" \
  "$f/request.json" /models/invented.gguf --port 9090
python -m oc capacity study "$f/baseline.json" "$f/artifact.json" "$f/protocol.json"
```

The synthetic schedule plans an exact retrieval and two inference waves.
It refuses one code request that exceeds context and exits with
`NO_DECISION`. The command example names an invented model path.

`capacity study` pins two artifact records from the same model revision,
tokenizer, template and licence, plus the backend build, machine, corpus,
evaluation and quality criteria. The 84 cells compare reference precision
and quantized weights on scientific, code and mathematical tasks, and include
exact document retrieval as a separate control. The plan holds input lengths,
session counts and cold or warm conditions fixed within each comparison.
It records the target sample count and calls for quality, time to first
token, total latency, throughput, memory and energy observations. Test
quality against the frozen criteria before trading it for speed or memory.
An approved operator must verify the model's dimensions, quantization support
and command behavior before collecting any live measurements.

## Artifact records

A record pins the weights, model card, tokenizer, chat template, quantization
and licence separately, because each can change alone. `verify_files` requires
exactly the recorded files. Formats that can run code when loaded, such as
pickled weights and Python files, are refused.

Optionally supply a router card so this check also verifies both pins together.

```bash
PYTHONPATH=src python -m oc capacity verify-artifact record.json /local/model --card card.json
```

## Capacity protocol

```bash
PYTHONPATH=src python -m oc capacity plan
```

This prints the matrix: each candidate at 4k, 16k and 32k input tokens, one and
two sessions, cold and warm. It is a dry run, and its `consent` fields can only
be false.

To measure, once the owner consents:

1. Recheck each candidate's availability, licence and context limit at its
   source. Then write its artifact record.
2. Use one machine per cell, with no other load. Record 20 successful samples.
   A cold sample starts the server and clears the file cache; a warm one follows
   a completed request.
3. Record every attempt, including failures. Report `null` for what the machine
   cannot measure, such as energy.
4. Use the public development tasks from #10 for quality, and exact retrieval as
   the baseline.
5. Run `oc capacity report`.

The report shows p50 for any qualifying sample count and p95 only from 20. A
sample must have the exact planned input length per prompt and stay within the
cell's output budget. Mismatches stay in the attempt count and are excluded
from successful sample distributions and completion. Embedding and reranking
cells have zero generated tokens and may omit time to first token. Simulated
samples are counted separately. A person decides whether to approve an artifact
after reviewing the qualification evidence.

The invented [capacity samples](../tests/fixtures/synthetic/runtime/) include
a simulated 16K request and a short payload labelled as a measured 16K request.
Neither supplies a successful measurement for that cell.

## Candidates

`candidates.json` lists the models named in #28. Their licences and context
limits were read from search excerpts, because Hugging Face is not reachable
from the build environment. They are marked unverified and must not be copied to
a model card without checking. The issue named the hosted candidates; newer
versions may exist when measurement starts.

Use the same pinned corpus, evidence revision and public development cases in
each comparison. Record the exact-retrieval baseline with the same queries and
scoring. Freeze labels, thresholds and acceptable abstentions before collecting
measurements.

| Candidate | Offline fixture specification |
|---|---|
| `Qwen3.5-9B` | Answer a supported question with exact citations, then abstain when the evidence is absent or outdated. Add a modality case only when the pinned artifact and backend support it. |
| `Qwen3-Coder-30B-A3B-Instruct` | Draft a patch against a pinned synthetic revision. Use deterministic read-only checks to score applicability, behavior and tool permission handling. |
| `Qwen3-Embedding-0.6B` | Retrieve labelled passages under project, revision and rights constraints. Compare recall at a frozen cutoff with exact retrieval. |
| `Qwen3-Reranker-0.6B` | Rerank a fixed authorized passage list that includes contradictory and stale evidence. Compare ranking quality with the original order. |
| `GPT-5.4` and `Claude Sonnet 4.6` | If explicitly authorized, use the same public generation fixtures and record the deployment identifier and terms. |

Check primary model cards, weights availability, license text, tokenizer,
template and backend support at the exact revision before proposing an
artifact for qualification. The matrix and fixtures leave this step open.

## Limits

- No latency, memory, throughput, energy or quality has been measured.
- The adapters have not been run against real servers.
- Private local compute roadmap and E07 resource records were unavailable.
  Development and regression cases use invented artifacts and measurements.

## Owner-scoped local development gateway

The optional Python entry point `oc.runtime.development.run_public_development`
makes a real HTTP completion request to an operator-started llama.cpp server.
The ordinary adapter methods and the `capacity` CLI remain dry-run interfaces.
The gateway has one fixed destination host, the numeric IPv4 loopback address.
It uses one port supplied by the local operator, sends one text completion
request, and cannot follow redirects, select another host, start a server or
download weights. The response is buffered until the terminal event and
usage agree with the request. The socket is closed on cancellation or deadline.
Server-side cancellation is a separate capability that has to be verified on
the actual server build.

### To prepare an authorized first run

1. On a trusted, network-isolated workstation, obtain approval for the exact
   llama.cpp build and local GGUF snapshot. Record the router card, artifact
   manifest, tokenizer and template revisions, license, memory limits and
   backend capability. Keep them outside version control when private.
   Prepare a pinned tokenizer callback that applies the exact same
   special-token rules as the server. Do not substitute a word estimate.
2. Run `oc capacity verify-artifact record.json /local/model --card card.json`
   and `oc capacity launch-review` for one slot. Print and independently
   review the installed server's supported flags. With an already installed
   compatible build and the approved GGUF, the process is started by the
   operator, for example:

   ```bash
   llama-server --host 127.0.0.1 --port 9090 --parallel 1 --ctx-size 4096 \
     --alias onconsensus-public-dev --model /local/model/model.gguf
   ```

Use an exclusive local serving slot and explicit resource isolation outside
this client. It serializes its own process only. Attest the loaded
   weights and backend build, selected tokenizer, current memory allocation,
   server alias, loopback binding and egress controls on that host. A server's
   alias and reported token counts alone cannot authenticate its loaded model.
3. Build an `InferenceRequest` from a public or synthetic approved prompt.
   Compute the exact review subject with `LocalDevelopment.scope`. Use the
   trusted #6 registry to obtain a time-limited `generation_activation` from
   the release owner for this digest. A changed input, capability snapshot,
   alias, port or output budget needs a separate activation. The calling
   operator supplies the current trusted UTC timestamp, the real review
   registry, and the pinned tokenizer. A self-created registry does not
   convey permission.

   ```python
   from threading import Event

   from oc.runtime.adapters import InferenceRequest
   from oc.runtime.development import LocalDevelopment, run_public_development
   from oc.runtime.scheduling import discover

   request = InferenceRequest(approved_public_prompt, max_output_tokens=128)
   settings = LocalDevelopment(9090, "onconsensus-public-dev", timeout_ms=15000)
   capability = discover(artifact, metadata, as_of=current_utc)
   review_subject = settings.scope(
       request,
       artifact_digest=capability.artifact_digest,
       capability_digest=capability.metadata_digest,
   )
   # After an independent owner decision is recorded for review_subject:
   completion = run_public_development(
       settings,
       request,
       artifact=artifact,
       artifact_directory=model_directory,
       card=router_card,
       metadata=metadata,
       reviews=trusted_reviews,
       as_of=current_utc,
       count_tokens=pinned_tokenizer,
       cancel=Event(),
   )
   ```

4. Keep generated text in local development storage. The typed exchange receipt
   gives scope, artifact, activation, capability and output digests and token
   counts. Hold the model/process attestation alongside it to establish a live
   run. Preserve failed attempts separately in the operations harness. Compare
   measured throughput, latency, context limits and peak memory only after
   collecting real measurements under the approved #28 protocol.

The protocol tests use a synthetic loopback peer with no weights. They supply
no evidence of model competence or backend compatibility. This path currently
supports llama.cpp text completion with server-sent events and usage,
declines private or dynamic prompt scopes by requiring exact owner approval,
and provides no remote fallback. Ollama, MLX-LM and vLLM still need separate
protocol verification and authorization. Structured tool dispatch remains
a separate boundary.
