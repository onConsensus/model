"""Builds the synthetic crypto records. All of them are invented.

No key pair stands behind any key, and no signature was ever produced: the
values are digests of the labels below. Run `python tests/crypto/cases.py` to
rewrite the committed files; a test fails if they differ.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import oc_testing
from crypto.wave_cases import wave_files
from oc.core.canonical import canonical_bytes, digest_bytes, pretty

type Doc = dict[str, Any]

BALLOT = canonical_bytes({"proposal": "invented-7", "vote": "yes"})
RECORDS = {
    "keys.txt": b"Invented key ceremony and event log.\n",
    "receipt.txt": b"Invented receipt from an independent timestamp service.\n",
    "roster.txt": b"Invented roster of key holders.\n",
    "privacy.txt": b"Invented privacy parameters.\n",
    "setup.txt": b"Invented setup ceremony.\n",
    "licence.txt": b"Invented licence.\n",
    "approval.txt": b"Invented approval.\n",
    "run.txt": b"Invented test run.\n",
}
SPEC = {"name": "Invented specification", "revision": "fixture 1"}
LIBRARY = {"name": "invented-library", "version": "1.0"}


def support(name: str) -> Doc:
    return {"path": name, "digest": digest_bytes(RECORDS[name])}


def invented(label: str) -> bytes:
    """32 bytes with no key pair or signature behind them."""
    return bytes.fromhex(digest_bytes(f"invented {label}".encode()).removeprefix("sha256:"))


SIGNING_TIME = "2026-06-01T12:00:00Z"


def signing_record(name: str, end: str = SIGNING_TIME, *, start: str | None = None) -> bytes:
    return pretty(
        {
            "schema_version": "1.0",
            "key_id": f"key-{name}",
            "public_key_digest": digest_bytes(invented(f"public key {name}")),
            "object_digest": digest_bytes(BALLOT),
            "signature_digest": digest_bytes(invented(f"signature {name}") * 2),
            "purpose": "vote",
            "not_before": start or end,
            "witnessed_at": end,
        }
    ).encode()


RECORDS.update({f"time-{name}.json": signing_record(name) for name in "abc"})


def event(kind: str, at: str | None, cause: str | None = None, of: str = "keys.txt") -> Doc:
    return {"kind": kind, "at": at, "cause": cause, "support": support(of)}


ACTIVE = event("ACTIVATED", "2026-01-01T00:00:00Z")


def key(name: str, *events: Doc, **changes: Any) -> Doc:
    public = invented(f"public key {name}")
    return {
        "key_id": f"key-{name}",
        "algorithm": "Ed25519",
        "public_key": public.hex(),
        "public_key_digest": digest_bytes(public),
        "holder": {"label": f"Invented member {name}", "support": support("roster.txt")},
        "purposes": ["vote"],
        "events": [ACTIVE, *events],
        **changes,
    }


def history(*keys: Doc, **changes: Any) -> Doc:
    return {
        "schema_version": "1.0",
        "history_id": "history",
        "synthetic": True,
        "known_until": "2026-12-01T00:00:00Z",
        "keys": list(keys),
        **changes,
    }


def signature(name: str, **changes: Any) -> Doc:
    return {
        "signature_id": f"signature-{name}",
        "key_id": f"key-{name}",
        "algorithm": "Ed25519",
        "value": (invented(f"signature {name}") * 2).hex(),
        "recorded_outcome": "VALID",
        "signed_by": SIGNING_TIME,
        "time_basis": "INDEPENDENT",
        "support": support("receipt.txt"),
        "time_evidence": support(f"time-{name}.json") if name in "abc" else None,
        **changes,
    }


def record(*signatures: Doc, required: int | None = 1, **changes: Any) -> Doc:
    return {
        "schema_version": "1.0",
        "record_id": "record",
        "synthetic": True,
        "card_id": "digital-signature",
        "specification": SPEC,
        "object": {"object_id": "ballot", "digest": digest_bytes(BALLOT)},
        "purpose": "vote",
        "required_keys": required,
        "signatures": list(signatures),
        **changes,
    }


def proof(**changes: Any) -> Doc:
    statement = digest_bytes(b"Invented: exactly two of four values are one.")
    return {
        "schema_version": "1.0",
        "record_id": "proof",
        "synthetic": True,
        "card_id": "snark",
        "specification": SPEC,
        "library": LIBRARY,
        "reported_statement": statement,
        "checked_statement": statement,
        "verification_key": digest_bytes(b"Invented verification key"),
        "setup": {"kind": "TRUSTED", "support": support("setup.txt")},
        "recorded_outcome": "VALID",
        "private_witness": True,
        "zero_knowledge": "CLAIMED",
        "support": support("run.txt"),
        **changes,
    }


def number(value: str) -> Doc:
    return {"form": "NUMBER", "value": value}


def ln(value: str) -> Doc:
    return {"form": "LN", "value": value}


def release(name: str, epsilon: Doc | None, delta: str | None = "0") -> Doc:
    return {"release_id": name, "epsilon": epsilon, "delta": delta}


def privacy(*releases: Doc, **changes: Any) -> Doc:
    return {
        "schema_version": "1.0",
        "record_id": "privacy",
        "synthetic": True,
        "card_id": "differential-privacy",
        "model": "CENTRAL",
        "unit": "One invented respondent",
        "neighbours": "REPLACE_ONE",
        "contribution_bound": 1,
        "flip_probability": None,
        "releases": list(releases),
        "other_releases": "NONE",
        "accounting": "BASIC",
        "total": None,
        "permitted_uses": ["publication"],
        "support": support("privacy.txt"),
        **changes,
    }


def vectors(run: Doc | None = None, **changes: Any) -> Doc:
    return {
        "schema_version": "1.0",
        "set_id": "vectors",
        "synthetic": True,
        "card_id": "digital-signature",
        "source": {
            "source_id": "src.invented-vectors",
            "project": "onconsensus",
            "kind": "repository_file",
            "repository": "onConsensus/synthetic",
            "revision": "fixture:crypto-v1",
            "path": "vectors.json",
            "digest": digest_bytes(b"Invented vectors"),
            "sensitivity": "public",
        },
        "specification": SPEC,
        "input_format": "Raw bytes, hex in JSON",
        "rights": {
            "state": "GRANTED",
            "licence": "Invented licence",
            "support": support("licence.txt"),
        },
        "approval": {"state": "APPROVED", "support": support("approval.txt")},
        "private_material": "NONE",
        "run": run,
        **changes,
    }


def run(passed: int = 5, failed: int = 0, skipped: int = 0, **changes: Any) -> Doc:
    return {
        "library": LIBRARY,
        "specification": SPEC,
        "input_format": "Raw bytes, hex in JSON",
        "passed": passed,
        "failed": failed,
        "skipped": skipped,
        "support": support("run.txt"),
        **changes,
    }


def committed() -> dict[str, bytes]:
    """The files under tests/fixtures/synthetic/crypto."""
    documents = {
        "history.json": history(
            key("a"),
            key("b", event("REVOKED", "2026-05-01T00:00:00Z", "ROTATION")),
            key("c"),
        ),
        "signatures.json": record(signature("a"), signature("b"), signature("c"), required=2),
        "privacy.json": privacy(
            release("first", number("0.5")),
            release("second", number("0.25")),
            total={"epsilon": number("0.75"), "delta": "0"},
        ),
        "privacy-incomplete.json": privacy(release("only", number("0.5")), unit=None),
        "privacy-unknown-epsilon.json": privacy(release("only", {"form": "NUMBER", "value": None})),
        "threshold-record-only.json": record(signature("a"), card_id="threshold-signature"),
        "proof-other-statement.json": proof(
            checked_statement=digest_bytes(b"Invented: four values add up to two.")
        ),
        "proof-contradictory-setup.json": proof(
            card_id="kzg-commitment",
            setup={"kind": "TRANSPARENT", "support": support("setup.txt")},
        ),
        "vectors-unverified-rights.json": vectors(
            run(), rights={"state": "UNKNOWN", "licence": None, "support": None}
        ),
    }
    files = {name: pretty(document).encode() for name, document in documents.items()}
    files["ballot.json"] = BALLOT
    files.update({f"records/{name}": data for name, data in RECORDS.items()})
    return files | wave_files()


if __name__ == "__main__":
    oc_testing.write_tree(oc_testing.FIXTURES / "crypto", committed())
