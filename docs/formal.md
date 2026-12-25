# Formal

`oc.formal` reads a mathematical claim together with its premises and the
evidence recorded for it, and says what that evidence supports (#17). It proves
nothing and starts no checker.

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
| `graph` | The dossier as typed claims for the claim graph |
| `verify` | Whether the cited lines still match local checkouts |

A dossier of your own needs `--file` and, for its sources, `--evidence` with an
evidence register.

`review` exits with `0` if everything is supported, `4` if something is open and
`3` if something is rejected or invalidated.

## In the claim graph

`oc formal graph` writes the statements as claims, under the rules in
[systems](systems.md#cards-in-the-claim-graph).

- Stipulated statements become assumptions. Other inputs become `derived_from`
  links.
- Quantified domains become the population. The graph does not let a claim rest on
  one with another population, so a bounded check never carries a wider claim.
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
- **Pins.** Every premise and input carries the digest of the wording it was read
  with. The digest includes the domains.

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

An exception keeps the bounds it was found under, and counts wherever the dossier
refers to it. A conclusion is never stronger than its weakest input. If a premise
or input is open or rejected, the statement above it is `OPEN` with
`FORMAL_INPUT_UNSUPPORTED`, and `caused_by` names where the problem starts.

## Shipped dossiers

| Dossier | Shows |
|---|---|
| `raft-membership-overlap` | A cited lemma with two checked instances, and a conclusion left open because the source's errata report a bug |
| `two-server-change-control` | A small exception, on purpose |
| `broadcast-unforgeability` | A theorem with a proof script but no recorded prover output |
| `casper-finality` | Conclusions that fall together when the two-thirds assumption is withdrawn |
| `sailfish-agreement` | A bounded model that is not a proof |

## Limits

- Steps between statements about different properties are checked for premises,
  support and strength, not for logical validity. Quantifiers are compared only
  between statements with the same `predicate`.
- `covers`, `extent` and `size` are the author's word.
- TLC logs name neither the constants nor the properties that held. `describe`
  adds them, and the statement must cite where they come from.
- TLC compares states by hash. Its runs count as checks within bounds here, not
  as proofs.
- The TLA+ manifests record expected results without a checker version, so
  statements that rest on them stay open.
