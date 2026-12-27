# Router

`oc.router` decides where one step of a task may run: an exact tool, a
qualified model, or nowhere. It runs no model itself.
Refers to [#19](https://github.com/onConsensus/model/issues/19).

**No model is qualified today.** On the command line every model is refused, and
only exact tools are routed. That is the intended state.

## Order

1. **People first.** Approving a claim, releasing an edition, merging a patch
   and interpreting rights are never routed.
2. **Exact tools.** If an operation has a deterministic answer, only that tool
   may give it. When the tool is missing the router abstains; it never lets a
   model guess instead.
3. **Qualified local models.**
4. **A hosted model**, only if the network is on, the policy allows
   `transfer_hosted` for every source, and a person permitted this exact task to
   go to this exact model.
5. **Abstain.**

Cards are filtered before they are ranked. Among eligible cards the router takes
the one that costs least, then needs least memory, then is fastest. Every
eligible card is already qualified for the complexity, so size earns nothing.

## Qualification

A card can claim a qualification, but the claim counts only if the review
registry (#6) holds the human decision it names. That decision covers the exact
artifact, quantization, runtime, context size, role, operations, complexity and
expiry. Changing any of them withdraws it. So editing the registry file cannot
qualify a model.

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
`independent_families` counts how many separate opinions a set of models can
give at most. Agreement between models is never an approval.

## Unknown facts

A fact nobody has established is `null` on the card, and `null` never satisfies
a requirement. Memory and latency also record whether they were `MEASURED`,
`ESTIMATED` or `UNKNOWN`. The capacity protocol (#28) produces the measurements.

## Try it

```bash
PYTHONPATH=src python -m oc route tests/fixtures/synthetic/router/exact
```

The result lists every card considered and each reason it was refused. It
contains no prompt or source text, and neither does the event that
`route_event` derives from it.
