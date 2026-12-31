"""Recorded proofs and test vector runs. Nothing is verified here."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import check_version
from oc.core.errors import Reason
from oc.core.schema import validate
from oc.crypto.reasons import CryptoReason
from oc.crypto.support import MATCHES, Shelf, catalog, primitive


def assess_proof(record: Any, shelf: Shelf | None = None) -> dict[str, Any]:
    check_version(record)
    validate(record, "v1/crypto/proof_record.schema.json")
    shelf = shelf or Shelf()
    codes = primitive(record, "proof", "commitment", "randomness", "integrity")
    card = catalog().cards.get(record["card_id"])
    provenance, why = shelf.check(record["support"])
    codes += why
    if record["library"] is None:
        codes.append(CryptoReason.CRYPTO_LIBRARY_UNKNOWN)

    outcome = "UNKNOWN"
    if record["recorded_outcome"] == "INVALID":
        outcome = "RECORDED_INVALID"
        codes.append(CryptoReason.CRYPTO_PROOF_FAILED)
    else:
        codes.append(CryptoReason.CRYPTO_PROOF_NOT_CHECKED)
        if record["recorded_outcome"] == "VALID" and provenance == MATCHES:
            outcome = "RECORDED_VALID"

    if record["checked_statement"] is None or record["verification_key"] is None:
        statement = "UNKNOWN"
        codes.append(CryptoReason.CRYPTO_STATEMENT_UNKNOWN)
    elif record["checked_statement"] != record["reported_statement"]:
        statement = "DIFFERS"
        codes.append(CryptoReason.CRYPTO_STATEMENT_DIFFERS)
    else:
        statement = "MATCHES"

    found, why = shelf.check(record["setup"]["support"])
    codes += why
    kind = record["setup"]["kind"]
    required = () if card is None else card.facets["trust_setup"].values
    if kind != "UNKNOWN" and required and kind not in required:
        setup = "CONFLICT"
        codes.append(CryptoReason.CRYPTO_SETUP_CONFLICT)
    elif kind == "UNKNOWN" or found != MATCHES:
        setup = "UNKNOWN"
        codes.append(CryptoReason.CRYPTO_SETUP_UNKNOWN)
    else:
        setup = "DOCUMENTED" if kind == "TRUSTED" else "NOT_NEEDED"

    private, hiding = record["private_witness"], record["zero_knowledge"]
    if private is False:
        disclosure = "NOT_PRIVATE"
    elif (
        private
        and hiding == "CLAIMED"
        and card is not None
        and "MAY_DISCLOSE" in card.facets["disclosure"].values
    ):
        disclosure = "MAY_DISCLOSE"
        codes.append(CryptoReason.CRYPTO_DISCLOSURE_UNSUPPORTED)
    elif private and hiding == "CLAIMED":
        disclosure = "CLAIMED_PRIVATE"
    elif private and hiding == "NOT_PROVIDED":
        disclosure = "MAY_DISCLOSE"
        codes.append(CryptoReason.CRYPTO_MAY_DISCLOSE)
    else:
        disclosure = "UNKNOWN"
        codes.append(CryptoReason.CRYPTO_DISCLOSURE_UNKNOWN)
    result = {
        "schema_version": "1.0",
        "record_id": record["record_id"],
        "record_digest": digest_object("proof_record", record),
        "outcome": outcome,
        "statement": statement,
        "setup": setup,
        "disclosure": disclosure,
        "provenance": provenance,
        "reason_codes": sorted(set(codes)),
        "claim_truth": "NOT_ESTABLISHED",
        "implementation_conformance": "NOT_ESTABLISHED",
    }
    validate(result, "v1/crypto/proof_assessment.schema.json")
    return result


def assess_vectors(record: Any, shelf: Shelf | None = None) -> dict[str, Any]:
    """Whether a set of test vectors may be used, and what its recorded run shows."""
    check_version(record)
    validate(record, "v1/crypto/vector_set.schema.json")
    shelf = shelf or Shelf()
    unknown = primitive(record)
    refused: list[str] = []
    rights, approval = record["rights"], record["approval"]
    if rights["state"] == "DENIED":
        refused.append(Reason.RIGHTS_DENIED)
    elif (
        not rights["licence"]
        or rights["state"] == "UNKNOWN"
        or shelf.check(rights["support"])[0] != MATCHES
    ):
        unknown.append(Reason.RIGHTS_UNKNOWN)
    if approval["state"] == "REFUSED":
        refused.append(CryptoReason.CRYPTO_APPROVAL_REFUSED)
    elif approval["state"] == "PENDING" or shelf.check(approval["support"])[0] != MATCHES:
        unknown.append(CryptoReason.CRYPTO_APPROVAL_PENDING)
    if record["private_material"] != "NONE":
        listed = refused if record["private_material"] == "PRESENT" else unknown
        listed.append(CryptoReason.CRYPTO_PRIVATE_MATERIAL)
    use = "REFUSED" if refused else "UNKNOWN" if unknown else "ADMITTED"

    codes = refused + unknown
    conformance = "UNKNOWN"
    if record["run"] is None:
        codes.append(CryptoReason.CRYPTO_RUN_MISSING)
    else:
        conformance, why = _run(record, record["run"], shelf)
        codes += why
        if use != "ADMITTED":
            conformance = "UNKNOWN"
    result = {
        "schema_version": "1.0",
        "set_id": record["set_id"],
        "record_digest": digest_object("vector_set", record),
        "use": use,
        "conformance": conformance,
        "reason_codes": sorted(set(codes)),
        "security": "NOT_ESTABLISHED",
    }
    validate(result, "v1/crypto/vector_assessment.schema.json")
    return result


def _run(record: Mapping[str, Any], run: Mapping[str, Any], shelf: Shelf) -> tuple[str, list[str]]:
    differs: list[str] = []
    for name, missing, other in (
        (
            "specification",
            CryptoReason.CRYPTO_SPECIFICATION_UNKNOWN,
            CryptoReason.CRYPTO_SPECIFICATION_DIFFERS,
        ),
        ("input_format", CryptoReason.CRYPTO_FORMAT_UNKNOWN, CryptoReason.CRYPTO_FORMAT_DIFFERS),
    ):
        if record[name] is None or run[name] is None:
            differs.append(missing)
        elif record[name] != run[name]:
            differs.append(other)
    if set(differs) & {
        CryptoReason.CRYPTO_SPECIFICATION_DIFFERS,
        CryptoReason.CRYPTO_FORMAT_DIFFERS,
    }:
        return "NOT_COMPARABLE", differs
    provenance, codes = shelf.check(run["support"])
    codes += differs
    if run["library"] is None:
        codes.append(CryptoReason.CRYPTO_LIBRARY_UNKNOWN)
    if run["skipped"] or not run["passed"] + run["failed"]:
        codes.append(CryptoReason.CRYPTO_RUN_INCOMPLETE)
    if run["failed"]:
        return "VECTORS_FAILED", [*codes, CryptoReason.CRYPTO_VECTORS_FAILED]
    if codes or provenance != MATCHES:
        return "UNKNOWN", codes
    return "VECTORS_PASSED", []
