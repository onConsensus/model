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
  length limit is refused, because the missing part may be the qualification.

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

All of them listen on `127.0.0.1` only, run with downloads disabled and never
enable remote code. The MLX facts come from the source of mlx-lm 0.32.2. The
llama.cpp flags come from its server README, read on 24 December 2026.

## Artifact records

A record pins the weights, model card, tokenizer, chat template, quantization
and licence separately, because each can change alone. `verify_files` requires
exactly the recorded files. Formats that can run code when loaded, such as
pickled weights and Python files, are refused.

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

The report shows p50 for any sample count and p95 only from 20. It counts
simulated samples separately and never as measurements. It never recommends a
model: a person decides, with the qualification evidence.

## Candidates

`candidates.json` lists the models named in #28. Their licences and context
limits were read from search excerpts, because Hugging Face is not reachable
from the build environment. They are marked unverified and must not be copied to
a model card without checking. The issue named the hosted candidates; newer
versions may exist when measurement starts.

## Limits

- No latency, memory, throughput, energy or quality has been measured.
- The adapters have not been run against real servers.
