# Crypto

`oc.crypto` reads recorded cryptographic evidence: signatures, key histories,
proofs, privacy parameters and test vector runs (#16). It is read-only. It
creates no keys, signs nothing and contains no cryptographic algorithm of its
own beyond SHA-256 from the standard library.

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
| `verify` | Whether the cited lines still match local checkouts |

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

Test vectors are described, never copied. They are `ADMITTED` only with recorded
rights, a recorded human approval, a fixed specification and no private keys in
the file. A run is comparable only if specification and input format agree.
Passing vectors covers those cases of one library version. It is not a security
proof.

## Catalog

`src/oc/crypto/data` holds 29 entries in the format of the
[systems catalog](systems.md). Every field has exact source lines or a named gap.
A card describes a published primitive. It does not say that onConsensus uses it.

The symmetric and public-key encryption, Ed25519, ML-KEM, ML-DSA and hybrid TLS
migration entries include pinned OpenSSL documentation. The card and comparison
commands include source revisions, content digests and evidence roles.

## Known gaps

- **No approved vectors.** No signature has been verified with a real library.
  The adapter is tested against a stand-in. A person has to approve a public
  vector set first.
- **Sources not reached.** The primary hash standards, RFC 9381, RFC 8032 and the
  original papers of Shamir, Pedersen, Kate and others, Groth, and Dwork and
  others were not retrieved. The cards rest on annotations or drafts.
- **Verifiable delay functions** have two sourced fields out of ten.
- **OpenPGP and other signature containers** cannot be read. Record the
  signature by hand and leave unknown fields empty.
- Only Ed25519 can be checked. Threshold and aggregate signatures stay
  `RECORDED_ONLY`.
- The private P05, A05 continuity and P04 privacy references were unavailable.
