# Runtime

`oc.runtime` defines how a local model would be started, called and measured.
Refers to [#28](https://github.com/onConsensus/model/issues/28).

**Nothing here downloads, starts or calls a model.** Only the fake adapter
answers. The real adapters write a command for a person to review and refuse to
generate (`RUNTIME_LIVE_DISABLED`).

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

All of them listen on `127.0.0.1` only, run with downloads disabled and never
enable remote code. The MLX facts come from the source of mlx-lm 0.32.2. The
llama.cpp flags come from its server README, read on 24 December 2026.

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
