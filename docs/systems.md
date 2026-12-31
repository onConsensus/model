# Systems

`oc.systems` compares mechanisms by the assumptions their guarantees rest on.
It covers distributed systems and governance (#11). It answers from recorded
cards, offline and without a model.

## Run it

```bash
PYTHONPATH=src python -m oc systems compare raft tendermint
```

```bash
PYTHONPATH=src python -m oc systems progress raft --assume progress_timing=ASYNCHRONOUS
```

```bash
PYTHONPATH=src python -m oc systems count tests/fixtures/synthetic/systems/case-tie-without-rule.json
```

| Action | Answers |
|---|---|
| `cards`, `card` | What is recorded, its sources and its gaps |
| `compare` | Which recorded assumptions match, differ or are unknown |
| `query` | Whether required facets match at pinned catalog and evidence revisions |
| `progress` | Whether a published progress guarantee carries over to stated conditions |
| `implementation` | What an implementation documents, next to the mechanism it names |
| `count` | The result of a small invented vote under the rule as written |
| `process` | Rules, stages, turnout and readings of one decision process |
| `claims` | A card as a core claim record with its sources |
| `graph` | Cards as typed claims in a claim graph |
| `verify` | Whether every cited line still matches a local checkout |
| `governance` | Versioned institutional and theoretical profiles and cross-domain comparisons |
| `apportion` | Exact proportional allocation and a controlled change of house size |
| `pairwise` | Majority comparisons and a cycle witness for complete synthetic rankings |
| `game`, `incentives` | Pure Nash equilibria and unilateral reporting deviations in finite tables |
| `delegation`, `sortition` | Synthetic delegation resolution and exact selection probabilities |
| `verify-process` | Whether permitted structured evidence binds adoption and an effective rule interval |

Exit code `4` means that the evidence does not allow a conclusion.

## Cards

A card has a fixed list of facets for its kind, in `vocabulary.py`. Each facet
is a statement with at least one citation, or a named gap. The loader refuses
anything else.

- **Statements are our own words.** The citation holds a source, a line range
  and the digest of those lines, not a quotation.
- **Only values are compared.** `compare` never compares sentences. `SAME` means
  that the recorded values match, not that one guarantee implies the other.
- **Sources name revisions.** Card, comparison and progress reports give core
  source references with revisions and digests. A known work can have a section
  locator and remain `NOT_RETRIEVED`. Its annotation is a separate source.
- **Evidence has a level.** `PRIMARY` was written by the authors or maintainers,
  `IMPLEMENTATION` is code or its documentation, `EVIDENCE` is a recorded result
  and `SECONDARY` is an annotation. Comparisons that rest on an annotation
  carry `SYSTEMS_SECONDARY_ONLY`.
- **A paper that could not be read is a work, not a source.** It is listed as
  `NOT_RETRIEVED` and supports nothing.
- **An implementation is a separate record.** Its conformance is always
  `NOT_ASSESSED`, and a mechanism's guarantees are not copied to it. For example,
  the etcd library documents that a membership change takes effect when applied;
  the Raft dissertation says when appended.

Nothing here describes what onConsensus runs. Writing about a protocol is not
evidence of using it.

## Revision-pinned comparisons

The [comparison query contract](../contracts/v1/systems/comparison_query.schema.json)
names two cards, the catalog and evidence register digests, and at least one
required facet. Use `systems cards` to get the packaged digests. A query returns
`MATCHED` when the declared facets have equal recorded tokens. Differing
tokens, unknown values and prose without tokens each have a reason code and
return `NO_DECISION`. A stale pin returns `NO_DECISION` before comparing any
cards. The result carries the full assumption delta and the sources behind it.

```bash
fixtures=tests/fixtures/synthetic/systems
PYTHONPATH=src python -m oc systems query "$fixtures/compare-matching.json" --catalog "$fixtures"
```

The synthetic cases cover a match, unknown timing and a stale revision. A
match is limited to the requested facets and to what the sources record.
Check the guarantees and failure boundaries separately when applying a result.
For example, real-time ordering, a shared sequence respecting client program
order, causal visibility and convergence after updates stop are different
criteria. The causal card uses an annotated ordering model. It carries no
claim about a datastore's conformance.

## Progress

`progress` returns `CONDITIONAL` only if the fault model, timing, membership and
quorum are all recorded, all stated by the reader, and equal. Unknown timing
always gives `UNKNOWN`. The report includes the card's failure boundary so
matching the vocabulary cannot imply a runtime guarantee.

## Cards in the claim graph

`oc systems graph`, `oc crypto graph` and `oc formal graph` write typed claims for
the [claim graph](claims.md) (#7). Without `--onto` they start a new graph.

```bash
PYTHONPATH=src python -m oc systems graph raft --at 2026-12-25T00:00:00Z --valid-until 2027-06-25T00:00:00Z
```

Use `--onto GRAPH` to extend a graph and `--report` to see only what would change.
Write the output to a new file, not over the one it reads.

| In the card | In the graph |
|---|---|
| Card or implementation | Subject, such as `protocol/raft` |
| Facet | One claim, `systems.raft.quorum`, with the facet as predicate |
| Comparable values | A `category` object. Without any, the object is `true`: the statement as worded |
| Facets that a guarantee rests on | Assumptions, `stated`. Unrecorded ones are named in the qualifier |
| Citations | Sources with basis `STATED` |
| Gap | No claim. The report lists it |

- **A citation is not evidence.** Claims start as `hypothesis`, or as `theorem` or
  `observation` if a [dossier](formal.md) supports it. No evidence, review,
  approval or publication is written, so no exported claim is `supported`.
- **The setting is `editorial`** for cards. A simulation or field result cannot
  support one directly.
- **Exporting again adds nothing** unless something changed. A changed statement,
  assumption, source or validity gives a new revision, and so does a change below
  a derived claim.
- **Doubts are kept.** The graph records disputes per revision, so a new revision
  of a doubted claim starts as disputed, even if the doubt was settled before. A
  person settles it again.
- **A statement that a card no longer makes** is disputed with
  `SYSTEMS_NO_LONGER_STATED`. Only a person can retract it. A card that is gone
  altogether is not noticed.
- **A person may raise the nature** of a claim. The export keeps that until the
  statement changes.
- Observations and distinctions are not exported: they hold several statements.

## Votes and institutions

- A missing tie rule is never filled in. Every way of breaking the tie is tried;
  if they disagree the result is `UNDETERMINED` and all results are listed.
- The winner's share is given over continuing ballots and over all ballots. It is
  left out if it depends on a tie that no rule settles.
- Proposal, adoption and implementation each need their own evidence.
- The reported decision time selects a rule only when it matches the sole
  cited adoption timestamp and one cited rule interval covers that time.
  Conflicting or missing dates give `rule_version_outcome: NO_DECISION`.
  Stage rows carry cited dates in `at` and uncited dates in `claimed_at`.
  The process command returns the descriptive report even when rule selection
  abstains. A citation in a process record identifies the evidence asserted by
  the record. A reader still needs to check what the source says.
- Conflicting readings of a rule are kept side by side. None is preferred.
- Legitimacy is reported as recorded. No combination of steps or turnout
  produces it.
- `card` lists questions for the gaps. Questions assert nothing.

The Maine and EEC Council observations keep their original scope and say what
they do not cover.

The governance catalog also records collective action, delegation and
oversight, agenda control, and truthful reporting in voting. The off-chain
project example identifies who can approve a release and who can choose to
adopt it. Authority to reverse a decision remains a gap in that example.

## Governance reasoning

```bash
PYTHONPATH=src python -m oc systems governance majority@binary-v1 raft
PYTHONPATH=src python -m oc systems governance ranked-choice@irv-v1 approval@votekit-cdb97ef
```

The [governance ontology](../contracts/v1/systems/governance_ontology.schema.json)
distinguishes constitutive instruments, organizational and decentralized
governance, collective choice, social choice, game theory, and accountability.
Its profiles carry a revision, assumptions, citation roles, and relationships
such as whether a concept constrains or informs a rule. The fairness,
representation, participation and decision-efficiency facets have separate
evidence or an explicit gap. The comparisons carry no combined fairness score.
An objection procedure, falling share of the electorate, or number of count
rounds each answers a different question.

The comparison keeps institutional authority and participation separate from
the membership predicates, quorums, safety and timing of a technical consensus
protocol. An overlap in terminology carries no guarantee across domains.
Theoretical findings and documented rules are reported alongside separately
scoped observations. The Maine and EEC observations retain their evidence
bindings and original denominators. A finding about pure strategies or ballot
arithmetic supplies no observation about behavior.

### Synthetic decision models

```bash
export PYTHONPATH=src
fixtures=tests/fixtures/synthetic/systems/governance
python -m oc systems count "$fixtures/approval.json"
python -m oc systems apportion "$fixtures/seats-4.json" --compare "$fixtures/seats-5.json"
python -m oc systems pairwise "$fixtures/cycle.json"
python -m oc systems game "$fixtures/game.json"
python -m oc systems incentives "$fixtures/mechanism.json"
python -m oc systems delegation "$fixtures/delegated.json"
python -m oc systems sortition "$fixtures/draw.json"
```

- Approval ballots declare an unordered `approvals` list. Support is counted
  once per option per ballot. Report approval share over submitted ballots
  because total marks can exceed the number of people submitting them.
- Majority and supermajority cases use `BALLOT_THRESHOLD`. The rule names an
  affirmative option, an exact fraction, the comparison operator, and a
  denominator of valid ballots, participants or eligible members. A separate
  quorum can apply. An unsupported eligible denominator leaves the result
  unresolved.
- Instant runoff retains its declared elimination path, possible winners under
  other ties, and explicit exhausted-ballot treatment. Repeated elimination
  orders reuse the outcome for the same surviving set.
- [Apportionment](../contracts/v1/systems/apportionment_case.schema.json)
  supports largest remainder, D’Hondt and Sainte-Laguë. Use exact population or
  vote weights and an explicit ordering of groups for contested seats.
  An unresolved boundary leaves the remaining allocation open. Reports show
  exact seat and weight shares and quota checks. House-size comparison fixes
  the population, weights, allocation method and tie order. The three-group
  fixture shows why quota compliance and retaining seats when a house grows
  are separate criteria.
- Complete strict ranked ballots can produce a cyclic pairwise majority.
  The tool returns the specific cycle and pairwise counts. Arrow’s and
  Gibbard–Satterthwaite’s results have separate input, output and domain
  conditions described in the profiles.
- Normal-form games enumerate pure action profiles and unilateral deviations.
  The direct mechanism checks every declared truthful type and alternative
  report against the utility of the true type. Its result covers the supplied
  model and does not infer strategic behavior in an institution.
- Delegation resolves explicit direct votes, single-hop or transitive chains,
  and unsettled weight due to cycles, abstentions or an unsupported extra hop.
  Sortition calculates exact marginal inclusion and group nonrepresentation
  probabilities under uniform sampling from a fixed, disjoint roster. It
  performs no actual draw and estimates no effect of recruitment or refusal.

The fixture exercise files include expected majority margins, seats, utility
gains, and probability fractions. The tests replay the cases and check each
requested answer against its independently specified value.

### Verify an adoption and rule revision

`process` describes the evidence claimed by a record. For verification, use
`verify-process FILE --evidence REGISTER --evidence-digest DIGEST --sources ROOT
--policy POLICY --policy-revision DIGEST --audience AUDIENCE --as-of UTC`.
Add `--reviews LEDGER` when the policy needs human rights decisions. The
authorized snapshot layout is `ROOT/<owner>/<repository>/<source.path>`.

The verifier evaluates local retrieval rights for the whole file and each
cited span before accessing bytes. It checks full-file and span digests,
register and policy revisions, and the decision date against the supplied
cutoff. A
[structured adoption witness](../contracts/v1/systems/governance_attestation.schema.json)
must name the exact record, adoption date and applicable rule version. A
separate rule witness binds that version and its effective interval. The
cited span in each structured witness holds one JSON object. Prose can support
human review, while the verifier abstains if the required typed binding is
missing. A matching binding establishes the content of permitted records.
Source authority, legal interpretation and institutional legitimacy remain
questions for independent review.

## Data

`src/oc/systems/data/evidence.json` lists sources as core `SourceRef` values at
exact revisions, so the index (#4) can resolve them.

To check the citations, clone the listed repositories at the listed revisions
into `<directory>/<owner>/<repository>` and run:

```bash
PYTHONPATH=src python -m oc systems verify <directory>
```

## Known gaps

- The original papers were not reachable when the cards were written. Cards for
  PBFT, HotStuff, Ouroboros, proof of work, FLP, CAP and others rest on
  onConsensus annotations, and Viewstamped Replication on one article.
- Civic sortition is represented by a documented stratification example and a
  separate synthetic uniform model. Evidence for any institution’s recruitment
  and allocation effects remains case-specific.
- Narwhal and Tusk, Egalitarian Paxos and leaderless consensus have little more
  than their fault model or status.
- Quorum enumeration stops at 12 members, and cases at 8 options.
- The private P02, P08 and D02 references were unavailable. The new public
  entries use locators in the pinned website annotation snapshot. The
  synthetic cases exercise the software. They provide no independent
  scientific validation of the recorded guarantees.
