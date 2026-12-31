# Router

`oc.router` decides where one step of a task may run: an exact tool, a
qualified model, or nowhere. It runs no model itself.
Refers to [#19](https://github.com/onConsensus/model/issues/19).

**No candidate model has been qualified.** The command line can take a local
`--review-ledger` to check exact human decisions. Without a matching review,
the available routes are exact tools and abstention.

## Order

1. **People first.** Approving a claim, releasing an edition, merging a patch
   and interpreting rights are never routed.
2. **Exact tools.** If an operation has a deterministic answer, only that tool
   may give it. When the tool is missing the router abstains; it never lets a
   model guess instead.
3. **Qualified local models.**
4. **A hosted model for public sources**, only if the network is on, the policy allows
   `transfer_hosted` for every source, and a person permitted this exact task to
   go to this exact model.
5. **Abstain.**

Cards are filtered before they are ranked. Among eligible cards the router takes
the one that costs least, then needs least memory, then is fastest. Every
eligible card is already qualified for the complexity, so size earns nothing.

## Qualification

A card can claim a qualification, but the claim counts only if the review
registry (#6) holds the decision it names from a verifier or scientific reviewer.
The subject binds the full model card and the specific role, operations,
complexity, evaluation digest and expiry. Changes to sensitivity, family,
modalities, tools, license or capacity require a new decision. Receipts for the
older partial digest need to be reissued after review.

A real local card names a tokenizer revision, template digest and accelerator.
The environment records available bytes per target using `devices`, keyed by
`cpu`, `metal` or `cuda`. The router checks that pool for the selected accelerator.
`oc capacity verify-artifact --card` checks that the installed files match the
router's artifact, tokenizer, template, quantization and license pins.

Set `local_only` to refuse hosted routes even when the task holds a valid
transfer receipt. Set `require_measured_workload` to require one current
local observation with at least 20 matching samples, p95 latency and peak
memory. It must bind the exact card, request and environment snapshot,
including the machine digest and local backend build. Review the referenced
evidence before supplying an observation. Missing, stale, ambiguous, or
estimated observations cannot satisfy this mode. The router uses the larger
of an observed resource requirement and the card's stated requirement.
Model qualification and current source rights still apply. The mode cannot
select a hosted card. An expired source-rights decision also blocks ranking.

## Operations and roles

`oc.router.roles` lists eleven specialist roles, the tools each may use and the
operations they own. The task names the operation. The router does not classify
free text, because a misread question could then select a weaker path.

Every tool named there is registered by the area that owns it, and a test keeps
it that way. An operation keeps its own name where the tool is called something
else:

| Operation | Tool | What it answers |
|---|---|---|
| `citation.check` | `citations.check` | Whether an article's citations match held sources |
| `trace.explain` | `consensus.analyze` | What one recorded trace shows |
| `crypto.conformance` | `crypto.vectors` | Whether test vectors may be used, and what a recorded run shows |
| `proof.review` | `formal.review` | What the recorded evidence of a claim supports |

None of these runs a protocol, a proof checker or a cryptographic library.
If a tool is not installed, its operation abstains with
`ROUTER_TOOL_UNAVAILABLE`.

## Independent review

Models that share training lineage share a `family`. A request for a second
opinion lists the families that produced the work in `exclude_families`.
Known aliases with the same artifact digest also share their group, even when
the cards use different family labels. `ensemble_options` returns correlation
groups over individually eligible local candidates from a digest-checked route.
It schedules no calls and adds no budget or permission. Agreement among their
outputs carries no independent verification or approval.

## Unknown facts

A fact nobody has established is `null` on the card, and `null` never satisfies
a requirement. Memory and latency also record whether they were `MEASURED`,
`ESTIMATED` or `UNKNOWN`. A number with `UNKNOWN` basis is ignored. The capacity
protocol (#28) produces the measurements.

## Try it

```bash
PYTHONPATH=src python -m oc route tests/fixtures/synthetic/router/exact
```

The result lists every card considered and each reason it was refused. It
contains no prompt or source text. `route_event` produces a compact summary
for display. Operations telemetry uses `oc.operations.telemetry.event_for`
with the full route and task to create an `EventSink` event.

The private local model roadmap and P06 authority record were unavailable.
The route fixtures use invented model cards and review receipts.
