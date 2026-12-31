# Crypto

`oc.crypto` reads recorded cryptographic evidence: signatures, key histories,
proofs, privacy parameters and test vector runs (#16). It also describes
versioned mechanisms, compares proof systems and checks admitted public vector
bytes locally. The module reads evidence without writing to source repositories
or generating keys or signatures. Verification delegates to established libraries.

## Run it

```bash
PYTHONPATH=src python -m oc crypto card kzg-commitment
```

```bash
cd tests/fixtures/synthetic/crypto && PYTHONPATH=../../../../src python -m oc crypto signatures signatures.json --history history.json --object ballot.json --records records
```

| Action | Answers |
|---|---|
| `cards`, `card`, `compare` | What a primitive states, needs and does not cover |
| `signatures` | What the recorded signatures on one object are worth |
| `privacy` | Whether a privacy statement is complete, and whether a use is permitted |
| `proof` | Whether a recorded proof covers the statement that is reported |
| `vectors` | Whether test vectors may be used, and what a recorded run shows |
| `graph` | Primitives as typed [claims](systems.md#cards-in-the-claim-graph) for the claim graph |
| `verify` | Whether the original card citations still match caller-authorized checkouts |
| `profiles` | Which properties, setups, dependencies and limits are documented at an exact revision |
| `proof-compare` | How two proof profiles differ and whether supplied measurements share a scope |
| `security-claim` | Whether a property has documented support within the stated assumptions and threat model |
| `audit-profile` | Whether exact evidence bytes and cited lines match under current local rights |
| `verify-vectors` | Whether an approved public corpus matches expectations in an available library |

Exit codes: `0` everything needed was shown, `3` something speaks against it,
`4` something is unknown. `proof` never exits with `0`, because it verifies
nothing.

## Signatures

Each state is reported separately. None implies another.

| State | Question |
|---|---|
| `object_identity` | Are these the exact bytes that were signed? |
| `authenticity` | Did an established library accept the signature here, or did someone only report it? |
| `key_state` | Was the key usable when the signature existed? |
| `purpose` | May this key sign for this purpose? |
| `holder` | Is there a record of who holds the key? |
| `provenance` | Are the supporting files present and unchanged? |
| `claim_truth`, `peer_review`, `authorization` | Always `NOT_ESTABLISHED`. The contract allows no other value |

A signature counts towards `required_keys` only if it was verified here over the
exact bytes, the key was valid and permitted, and every supporting file matches.
A key counts once. A history that gives one public key two names is refused,
because the second name could hide a revocation.

- **Another encoding.** If the content agrees only after a change of encoding,
  the result is `SERIALIZATION_DIFFERS` and names the change. The signature is
  not carried over.
- **Time.** `signed_by` is a time at which the signature already existed. It
  bounds the end of the possible signing window. A usable window also needs
  an independently recorded `not_before` bound. Supply `time_evidence` as a
  path and digest for a [signing-window record](../contracts/v1/crypto/signing_window.schema.json).
  It must match the key ID, public-key digest, signature digest, object digest,
  purpose and `signed_by` time. The assessment exposes the matched bounds.
- **Revocation.** The whole recorded window must be inside an allowed key
  interval. A window that crosses rotation, expiry or compromise leaves
  `key_state` at `UNKNOWN`. A signature wholly after the event cannot count.
  An uncertain revocation cause or compromise date also leaves validity open.
- **History.** `known_until` says how far the history reaches. Later events
  cannot be seen.

Evidence files are caller-authorized local records. A digest check establishes
their byte identity. Independent review must establish the authority of the
source and how it obtained the signing bounds. A signature can pass the
library check even when its key state is unresolved.

Verification needs the optional `cryptography` package. It supports Ed25519 and
uses the public-key call only. Without the package a signature stays
`RECORDED_ONLY`. The threshold and BLS aggregation cards use recorded metadata
only. An ordinary signature cannot count towards either requirement.

## Privacy

A statement is `COMPLETE` when it names the mechanism, model, protected unit,
neighbour relation, contribution bound, and epsilon and delta of every release,
and says that no other release exists. Several releases also need an accounting
rule. Only basic addition is supported.

- A published total below the sum is `INCONSISTENT`.
- Randomized response is checked against its flip probability `p`: a report has
  a loss of ln((1 - p) / p), and several reports of one unit add up. Rounding a
  limit down is reported.
- Values are exact decimals, fractions or logarithms. Floats are refused.
- A null epsilon value leaves the stated parameters incomplete, including
  when the surrounding record names a numeric or logarithmic form.
- A use is `PERMITTED` only if it is listed, the statement is complete and its
  supporting file matches.

## Proofs and test vectors

A proof record compares the reported statement with the one that the
verification key and public inputs encode. It also reports the setup and whether
a private witness might be disclosed. The setup check uses the chosen catalog
entry's documented construction, such as Groth16 or KZG. It flags incompatible
setup metadata and unsupported witness-privacy claims for the documented
Winterfell implementation.

The `vectors` command assesses recorded metadata and runs. It requires a fixed
specification, matching format, recorded rights and human approval, and a
declaration that the file holds no private keys.

### Exact-byte execution

`verify-vectors` accepts a [vector-set record](../contracts/v1/crypto/vector_set.schema.json)
with an exact `dataset` source. The [approval record](../contracts/v1/crypto/vector_execution_approval.schema.json)
binds the corpus digest and revision, the specification and format, the rights
record, the policy revision, the audience and the time window. Use
`oc.crypto.vectors.vector_subject(record)` to compute the subject digest given
to the custodian. Provide the scoped approval through a separately managed
records directory and an active `rights_grant` in the human review ledger.
The grant must be issued by the release owner and identify the digest of the
exact approval file. The custodian authenticates the ledger's provenance.

Provide `--records`, `--sources`, `--policy`, `--policy-revision`, `--as-of`,
`--audience` and `--reviews`. Place the authorized corpus at
`<sources>/<owner>/<repository>/<source.path>`. The tool evaluates
`retrieve_local` before opening the corpus. Unknown permissions and missing
backends leave the result unresolved. Withdrawals, stale approvals and
digest mismatches prevent successful execution.

| Input format | Specification name and revision | Adapter |
|---|---|---|
| `sha256-raw-hex-v1` | `FIPS 180-4`, `2015-08` | Python `hashlib.sha256` |
| `ed25519-raw-hex-v1` | `RFC 8032 / Ed25519`, `2017-01` | Optional `cryptography` public-key verification |

The adapter consumes exactly the bytes represented in the bounded hex corpus.
It checks each expected outcome and reports case IDs, counts, library version
and evidence digests. A passing run establishes conformance for those supplied
cases and that backend. Pure Ed25519 is the supported signature format.
Ed25519ctx, Ed25519ph, and signature container formats need distinct adapters.

### Proof profiles and provenance

```bash
PYTHONPATH=src python -m oc crypto proof-compare groth16@annotation-v1 winterfell@registered-v1
PYTHONPATH=src python -m oc crypto profiles distributed-key-generation@zf-2fcb787
```

[Mechanism profiles](../contracts/v1/crypto/mechanism_profiles.schema.json) bind
named revisions to the existing evidence register. They separate completeness,
soundness, knowledge soundness, zero knowledge, anonymity and post-quantum
claims. The assessment requires the exact profile digest and threat model, plus
every transitive assumption and verifiable source span. Assumptions supplied by
the caller remain premises. `DOCUMENTED_CONDITIONAL` confirms that the
curated characterization is traceable to approved exact bytes. It grants no
formal proof, implementation certification, or scientific approval.

Pass a [security-claim request](../contracts/v1/crypto/security_claim.schema.json)
to `security-claim` or an exact profile name to `audit-profile`, with the same
source and policy options as above. The resolver checks both whole-file and
span permissions because it reads the file to verify its digest. It verifies
the full source and locator digests against the named revision. Checkout
identity and authorization remain the operator's responsibility.

`proof-compare` reports setup and scope even when measured costs are missing.
For quantitative comparison use `--measurements LEFT_REF RIGHT_REF` and the
source and policy options. The refs identify separate
[measurement records](../contracts/v1/crypto/proof_measurement.schema.json).
A comparison requires the same artifact role, threat model, relation,
public inputs, environment, security scope and measurement convention.
Each row pins its own implementation, parameters, and profile. Values are
reported in bytes and nanoseconds. Comparability establishes no independent
reproduction or performance ranking beyond the supplied measurements.
The development fixtures use invented measurements.

## Catalog

`src/oc/crypto/data` holds 29 entries in the format of the
[systems catalog](systems.md). Every field has exact source lines or a named gap.
A card describes a published primitive. It does not say that onConsensus uses it.

The symmetric and public-key encryption, Ed25519, ML-KEM, ML-DSA and hybrid TLS
migration entries include pinned OpenSSL documentation. The card and comparison
commands include source revisions, content digests and evidence roles.

## Known gaps

- **External public vector sets still require approval.** Local SHA-256 known
  answers and a synthetic invalid Ed25519 signature exercise the verification
  paths. A custodian must approve an external RFC 8032 corpus before testing
  positive cases from that corpus.
- **Proof and post-quantum gaps remain explicit.** The curated profiles record
  implementation documentation, limited theorem annotations, and the threat
  models they describe. An exact security argument and authorized evidence of
  deployment are needed for broader claims. The module does not run SNARK,
  STARK, MPC, threshold, or post-quantum verifiers.
- **Sources not reached.** The primary hash standards, RFC 9381, RFC 8032 and the
  original papers of Shamir, Pedersen, Kate and others, Groth, and Dwork and
  others were not retrieved. The cards rest on annotations or drafts.
- **Verifiable delay functions** have two sourced fields out of ten.
- **OpenPGP and other signature containers** cannot be read. Record the
  signature by hand and leave unknown fields empty.
- Ed25519 is the only supported signature verification adapter. Threshold and
  aggregate signatures stay `RECORDED_ONLY`.
- The private P05, A05 continuity and P04 privacy references were unavailable.
