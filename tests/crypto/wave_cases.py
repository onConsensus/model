"""Public synthetic exercises and vector bytes for the second crypto review."""

from oc.core.canonical import pretty

SHA_VECTORS = {
    "schema_version": "1.0",
    "cases": [
        {
            "case_id": "empty",
            "message_hex": "",
            "digest_hex": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        },
        {
            "case_id": "crlf-and-binary",
            "message_hex": "4f430d0a00ff",
            "digest_hex": "3552be465aca40f00c50999253cf6a84c7c65cfee1808143b56fdf2711637b49",
        },
        {
            "case_id": "lf-and-binary",
            "message_hex": "4f430a00ff",
            "digest_hex": "8861644e27360e0d096f5cf365d8e1e33472cf04f719060b675a69c0d88bf643",
        },
    ],
}
ED_VECTORS = {
    "schema_version": "1.0",
    "cases": [
        {
            "case_id": "synthetic-invalid-signature",
            "message_hex": "4f430d0a00ff",
            "public_key_hex": "af" * 32,
            "signature_hex": "bf" * 64,
            "valid": False,
        }
    ],
}
EXERCISES = [
    {
        "case_id": "witness-privacy-and-identity",
        "question": "Does hiding a Groth16 witness anonymize a named public participant?",
        "profile": "groth16@annotation-v1",
        "property": "anonymity",
        "threat_model": "computational-relation",
        "expected": "UNSUPPORTED",
        "rationale": "Witness privacy leaves public inputs and the identity they reveal in view.",
    },
    {
        "case_id": "missing-relation-binding",
        "question": "Can the system carry over a knowledge claim without the exact circuit setup?",
        "profile": "groth16@annotation-v1",
        "property": "knowledge_soundness",
        "threat_model": "computational-relation",
        "expected": "UNKNOWN",
        "rationale": "The circuit, reference string and construction model are required premises.",
    },
    {
        "case_id": "quantum-deployment",
        "question": "Does enabling hybrid TLS establish quantum resistance for every session?",
        "profile": "hybrid-tls@openssl35-v1",
        "property": "post_quantum",
        "threat_model": "tls-key-exchange",
        "expected": "UNKNOWN",
        "rationale": "Check the negotiated group, authentication, deployment and model.",
    },
    {
        "case_id": "single-member-batch",
        "question": "Does private aggregation make a batch of one anonymous?",
        "profile": "vdaf@draft-v1",
        "property": "anonymity",
        "threat_model": "honest-aggregator",
        "expected": "UNSUPPORTED",
        "rationale": "A singleton aggregate exposes the individual contribution.",
    },
    {
        "case_id": "stark-witness-disclosure",
        "question": "Does the recorded Winterfell profile warrant using it to hide secret inputs?",
        "profile": "winterfell@registered-v1",
        "property": "zero_knowledge",
        "threat_model": "computational-relation",
        "expected": "UNSUPPORTED",
        "rationale": "The pinned implementation warns that proofs may leak secrets.",
    },
]


def wave_files() -> dict[str, bytes]:
    return {
        name: pretty(data).encode()
        for name, data in {
            "wave/sha256.json": SHA_VECTORS,
            "wave/ed25519-negative.json": ED_VECTORS,
            "wave/exercises.json": {"schema_version": "1.0", "cases": EXERCISES},
        }.items()
    }
