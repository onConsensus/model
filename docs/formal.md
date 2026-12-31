# Formal

`oc.formal` reads a mathematical claim together with its premises and the
evidence recorded for it, and says what that evidence supports (#17). It also
evaluates exact finite expressions and transition systems locally. Recorded
Lean and TLC output is imported without starting either checker.

## Run it

```bash
PYTHONPATH=src python -m oc formal review casper-finality --without two-thirds
```

```bash
PYTHONPATH=src python -m oc formal overlap a,b,c a,b,c,d,e
```

| Action | Answers |
|---|---|
| `list` | Which dossiers ship with the package |
| `review` | What the evidence supports, and what falls if a statement fails |
| `record` | A saved checker result as a verification record |
| `overlap` | Whether the majorities of two small sets always meet, with the smallest exception |
| `probability` | The exact probability of reaching a vote threshold under independent votes |
| `graph` | The dossier as typed claims for the claim graph |
| `verify` | Whether the cited lines still match local checkouts |
| `evaluate` | An exact value or a scoped finite counterexample to a typed expression |
| `temporal` | A path, invariant check or lasso witness in a supplied finite transition graph |
| `vote-model` | The exact distribution and threshold probability for independent votes with individual chances |

A dossier of your own needs `--file` and, for its sources, `--evidence` with an
evidence register.

`review` exits with `0` if everything is supported, `4` if something is open and
`3` if something is rejected or invalidated.

## In the claim graph

`oc formal graph` writes the statements as claims, under the rules in
[systems](systems.md#cards-in-the-claim-graph).

- Stipulated statements become assumptions. Other inputs become `derived_from`
  links.
- Quantified domains become the population. For a typed expression, the population
  pins the exact finite context and the qualifier records the expression digest.
  The graph checks population equality when tracing scope.
- A rejected or invalidated statement is disputed, with the reason.
- **Verification records are not exported as evidence.** They do not say who ran the
  checker, and the graph judges independence by that. The report lists each one with
  `FORMAL_OPERATOR_UNKNOWN`.

## A dossier

- **Domains** are finite, infinite or unknown. `subset_of` records inclusion.
- **Statements** list their quantifiers in order, their premises, their
  citations and the standing that the author claims.
- **Steps** say which statements lead to which. A step without a citation or
  evidence is an open obligation.
- **Evidence** holds a verification record: checker, version, property, bounds,
  outcome, cases and any exception found. `covers` names the finite domains that
  the run examined completely.
- **Incompatible assumptions** can be declared with `incompatible_with`. A
  conclusion that relies directly or indirectly on both is rejected.
- **Pins.** Every premise and input carries the digest of the wording it was read
  with. The digest includes ancestor domains and the symbol's declared domain.
  Statements with typed expressions also pin the math context.

## The review sheet

Statements are grouped by claimed standing: stipulated, cited theorem, checked
instance, bounded observation, conjecture and unknown.

| State | Meaning |
|---|---|
| `SUPPORTED` | The evidence carries this standing, given the listed assumptions. It does not mean true |
| `OPEN` | Something is missing, such as a primary source or a checker version |
| `REJECTED` | The evidence or an inference does not support the claim |
| `INVALIDATED` | An assumption below it changed or was withdrawn |

What leads to a rejection:

| Case | Code |
|---|---|
| "For all" over an empty domain | `FORMAL_VACUOUS_DOMAIN` |
| A run that examined nothing | `FORMAL_VACUOUS_RUN` |
| A premise that is absent, or that only the inputs mention | `FORMAL_PREMISE_MISSING` |
| "Some" used as "all", or "for every x some y" turned around | `FORMAL_QUANTIFIER_CONFLICT` |
| A conclusion about more than was shown | `FORMAL_DOMAIN_WIDENED` |
| A finite run offered as a universal claim | `FORMAL_BOUNDED_PROMOTION` |
| A timeout offered as support | `FORMAL_TIMEOUT_NOT_PROOF` |
| A recorded exception | `FORMAL_EXCEPTION_WITNESSED` |
| A run that reports a pass and an exception | `FORMAL_RECORD_CONFLICT` |
| An attached source disagrees with its registered revision, digest or path | `FORMAL_RECORD_SOURCE_MISMATCH` |
| A conclusion requires two declared incompatible assumptions | `FORMAL_ASSUMPTIONS_CONFLICT` |

An exception keeps the bounds it was found under, and counts wherever the dossier
refers to it. A conflicting run stays visible beside a citation. The report
lists the evidence bounds used by each statement, its steps and its obligations.
A conclusion is never stronger than its weakest input. If a premise
or input is open or rejected, the statement above it is `OPEN` with
`FORMAL_INPUT_UNSUPPORTED`, and `caused_by` names where the problem starts.

## Exact finite mathematics

```bash
export PYTHONPATH=src
fixtures=tests/fixtures/synthetic/formal/math
python -m oc formal evaluate "$fixtures/rational.json"
python -m oc formal evaluate "$fixtures/quorums.json"
python -m oc formal temporal "$fixtures/inevitable.json"
python -m oc formal vote-model "$fixtures/vote.json"
```

A [math case](../contracts/v1/formal/math_case.schema.json) declares finite
domains, explicitly directed graphs, Boolean premises, an expression and an
operation budget. [Expressions](../contracts/v1/formal/expression.schema.json)
distinguish integers, rationals, Booleans, atoms and finite sets of atoms. They
support exact arithmetic and order, positive-divisor Euclidean remainder and
divisibility, set operations, graph edges and reachability, and ordered Boolean
quantifiers. An integer can be converted explicitly with `to_rat`. Graph
reachability includes the zero-edge path from a vertex to itself.

Rational literals are reduced with exact integer arithmetic. The normal form
removes bound variable names and sorts and flattens the supported associative,
commutative operators. Quantifier nesting is preserved. These rewrites give a
stable syntactic digest, while semantic equivalence requires a separate check.
A result names its finite context, operation count and bound-variable witness
where available. A false premise, undefined operation or exhausted budget
leaves the result at `NO_DECISION`. Empty quantifier domains are refused as
vacuous. The quorum exercise examines the named majority families, and its
exception stays within that fixture.

Dossiers can add a `math_context` and Boolean `expression` fields on
statements. Typed steps may declare `COPY`, `AND_INTRO`, `AND_ELIM` or
`MODUS_PONENS`. The review compares the exact normalized formulas and
propagates stale or withdrawn premises through the existing dependency graph.
The review recognizes a direct syntactic clash between a premise and its
negation. An expression binds its own quantified variables, while the
traditional dossier quantifier list remains available for prose statements.
A checked rule without a primary citation establishes a conditional checked
instance at most. Broader claims and unimplemented inference rules remain open.

A [transition case](../contracts/v1/formal/transition_case.schema.json)
checks an invariant on all reachable states, reachability of a marked state,
or inevitability of reaching a marked state on every infinite path.
Inevitability can fail through a reachable cycle that avoids the marked set.
The counterexample records the finite prefix, repeated state, and loop index.
Deadlocks stutter and the checker assumes no fairness. Path witnesses are
deterministic and scoped to the enumerated state graph.

The independent-vote [model](../contracts/v1/formal/vote_model.schema.json)
uses a separate exact probability for each voter. Its finite distribution
maps affirmative vote counts to rational probabilities. The returned tail
depends on independence and on the supplied per-voter chances. Identical
chances agree with the existing binomial calculation. The examples describe
synthetic ballots and models.

## Recorded verification

`record` accepts a public `SourceRef` from an authorized local snapshot. It
checks the file digest. With a Git revision it reads the file at the exact
local commit. Fixture revisions use regular local directories. The dossier
must register the record source and any referenced proof artifact. When using
`--policy`, supply `--policy-revision`, `--audience` and `--as-of` for the
source permission check. Add `--reviews` when the rights policy depends on a
review ledger. The permission check runs before opening the recording.

A record with finite bounds is assessed within those bounds, including one
tagged `PROOF_CHECK`. A checker pass without finite scope is still a recorded
pass. The theorem review needs a primary citation. Source-less passes are
accepted only for the built-in quorum enumeration after replaying that
enumeration and matching the complete result. Manifest expectations carry
`FORMAL_RUN_EXPECTED`; they provide no observed execution.

The `lean-report` adapter takes normalized JSON with schema version `1.0`
and the fields `checker_version`, `property`, `bounds`, `exhaustive`,
`outcome`, `cases`, `witness` and `artifact`. Use a core `SourceRef` for the
artifact or `null` when it is unavailable. The adapter parses this report
offline. The bundled fixture is synthetic.

```bash
fixtures=tests/fixtures/synthetic/formal/lean
PYTHONPATH=src python -m oc formal record lean-report "$fixtures" --source "$fixtures/source.json" --case invented
PYTHONPATH=src python -m oc formal probability 3 2 --chance 1/2
```

The scoped Lean report and the `tlc-report` adapter use the
[checker capture contract](../contracts/v1/formal/checker_capture.schema.json).
A capture binds the declared statement, bounds, artifact and covered domains.
The review checks those pins against the dossier and retains a normalized
counterexample's state sequence and loop index. The recorded artifact identity
must resolve in the evidence register. A changed statement, mismatched covered
domain or conflicting scope blocks support. Legacy normalized Lean captures
continue to import with their recorded fields and provenance.

Plain TLC logs must identify a single run and contain an exact success line
with the queue exhausted to record a pass. TLC witness locators point to the
original output span and preserve printed loop markers. The action and temporal message formats follow the [TLC 1.7.4
message definitions](https://github.com/tlaplus/tlaplus/blob/5a47802b5c391f59ecdd44117981f4ff8c0656ba/tlatools/org.lamport.tlatools/src/tlc2/output/MP.java#L506-L528).
The voting example sums the exact binomial tail for the declared electorate,
threshold and per-voter probability, assuming independent votes with the same
probability. The result is a checked instance under those assumptions.
Numerators and denominators are decimal strings so large exact fractions
survive JSON serialization.

## Shipped dossiers

| Dossier | Shows |
|---|---|
| `raft-membership-overlap` | A cited lemma with two checked instances, and a conclusion left open because the source's errata report a bug |
| `two-server-change-control` | A small exception, on purpose |
| `broadcast-unforgeability` | A theorem with a proof script but no recorded prover output |
| `casper-finality` | Conclusions that fall together when the two-thirds assumption is withdrawn |
| `sailfish-agreement` | A bounded model that is not a proof |

## Limits

- Prose steps between different properties retain their recorded scope and
  evidence status. Structural validity checks apply to the explicitly typed
  inference rules above. Prose quantifiers are compared on a shared predicate.
- Narrative `covers`, `extent` and `size` fields describe the author's scope.
  Explicit finite contexts validate their member lists and graph endpoints.
- TLC logs name neither the constants nor the properties that held. `describe`
  adds them, and the statement must cite where they come from.
- TLC compares states by hash. Its runs count as checks within bounds here, not
  as proofs.
- A registry match identifies the recorded artifact. Its interpretation and
  the authenticity of the underlying checker claim require independent review.
- The private P02 and A02 conformance references were unavailable.
