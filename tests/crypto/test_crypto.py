import json
import sys
import types
from unittest import mock

import oc_testing
from crypto import cases
from crypto.cases import (
    BALLOT,
    event,
    history,
    invented,
    key,
    ln,
    number,
    privacy,
    proof,
    record,
    release,
    run,
    signature,
    vectors,
)
from oc.core.canonical import digest_bytes
from oc.core.schema import validate
from oc.crypto import library
from oc.crypto.keys import KeyHistory
from oc.crypto.privacy import assess_privacy
from oc.crypto.proofs import assess_proof, assess_vectors
from oc.crypto.signatures import assess_signatures, object_identity
from oc.crypto.support import Shelf, catalog

FIXTURE = oc_testing.FIXTURES / "crypto"
SHELF = Shelf(FIXTURE / "records")
LISTED = (
    "hash digital-signature threshold-signature bls-aggregate secret-sharing "
    "verifiable-secret-sharing multiparty-computation zero-knowledge-proof snark stark "
    "commitment kzg-commitment fri vrf vdf commit-reveal key-rotation forward-secrecy "
    "randomized-response differential-privacy secure-aggregation"
    " symmetric-encryption asymmetric-encryption ed25519 ml-kem ml-dsa post-quantum-migration"
).split()


class Accepting:
    """Stands in for a library. It accepts the invented values that it was given."""

    name = "invented-library"
    version = "1.0"
    algorithms = frozenset({"Ed25519"})

    def __init__(self, *names):
        self.known = {
            (invented(f"public key {n}"), BALLOT, invented(f"signature {n}") * 2) for n in names
        }

    def verify(self, algorithm, key, message, signature):
        return (key, message, signature) in self.known


def assess(document, keys=None, presented=BALLOT, shelf=SHELF, accepts="abc"):
    known = None if keys is None else KeyHistory(keys)
    return assess_signatures(document, known, presented, shelf, Accepting(*accepts))


class Fixtures(oc_testing.Case):
    def test_committed_files_match_the_builder(self):
        self.assertEqual(oc_testing.read_tree(FIXTURE), cases.committed())

    def test_replay_is_identical(self):
        def once():
            return json.dumps(assess(record(signature("a")), history(key("a"))))

        self.assertEqual(once(), once())


class Catalog(oc_testing.Case):
    def test_every_listed_primitive_has_a_card(self):
        self.assertEqual(set(LISTED) - set(catalog().cards), set())

    def test_every_field_has_a_source_or_a_named_gap(self):
        for card in catalog().cards.values():
            for name, facet in card.to_dict()["facets"].items():
                with self.subTest(card=card.card_id, facet=name):
                    self.assertNotEqual(bool(facet["citations"]), bool(facet["gap"]))

    def test_the_catalog_names_no_onconsensus_implementation(self):
        self.assertEqual(catalog().document["implementations"], [])


class ObjectIdentity(oc_testing.Case):
    def state(self, signed, presented):
        found = object_identity(digest_bytes(signed), presented)
        return found["state"], found["encoding"]

    def test_only_the_exact_bytes_are_exact(self):
        self.assertEqual(self.state(BALLOT, BALLOT), ("EXACT", None))
        self.assertEqual(self.state(BALLOT, None), ("NOT_CHECKED", None))
        self.assertEqual(self.state(BALLOT, b"other"), ("DIFFERENT", None))

    def test_other_encodings_of_the_same_content_are_named(self):
        pretty = json.dumps(json.loads(BALLOT), indent=2).encode()
        for signed, presented, name in (
            (BALLOT, pretty, "CANONICAL_JSON"),
            (b"a\nb\n", b"a\r\nb\r\n", "LINE_ENDINGS"),
            (b"a\r\nb\r\n", b"a\nb\n", "LINE_ENDINGS"),
            (b"a\n", b"a", "FINAL_NEWLINE"),
        ):
            with self.subTest(name):
                self.assertEqual(self.state(signed, presented), ("SERIALIZATION_DIFFERS", name))


class Signatures(oc_testing.Case):
    def one(self, *events, presented=BALLOT, shelf=SHELF, accepts="a", keys=None, **changes):
        keys = history(key("a", *events)) if keys is None else keys
        if (
            changes.get("signed_by") is not None
            and "time_evidence" not in changes
            and shelf is SHELF
        ):
            data = cases.signing_record("a", changes["signed_by"])
            root = self.tempdir()
            oc_testing.write_tree(root, {**cases.RECORDS, "time-a.json": data})
            changes["time_evidence"] = {"path": "time-a.json", "digest": digest_bytes(data)}
            shelf = Shelf(root)
        result = assess(record(signature("a", **changes)), keys, presented, shelf, accepts)
        return result, result["signatures"][0]

    def refused(self, found, state, code):
        result, row = found
        self.assertIn(code, row["reason_codes"] + result["reason_codes"])
        self.assertEqual(result["requirement"], {"required": 1, "accepted": 0, "state": state})

    def test_a_verified_signature_does_not_raise_any_other_state(self):
        result, row = self.one()
        self.assertEqual(result["requirement"]["state"], "MET")
        self.assertEqual((row["authenticity"], row["key_state"]), ("VERIFIED", "VALID"))
        self.assertEqual(row["reason_codes"], [])
        self.assertEqual(result["checked_with"], {"name": "invented-library", "version": "1.0"})
        for name in ("claim_truth", "peer_review", "authorization"):
            self.assertEqual(result[name], "NOT_ESTABLISHED")

    def test_the_contract_has_no_way_to_establish_truth_or_review(self):
        result, _ = self.one()
        for name in ("claim_truth", "peer_review", "authorization"):
            changed = {**result, name: "ESTABLISHED"}
            self.assertReason(
                "SCHEMA_INVALID",
                validate,
                changed,
                "v1/crypto/signature_assessment.schema.json",
            )

    def test_a_reported_result_is_not_a_check(self):
        result = assess_signatures(
            record(signature("a")), KeyHistory(history(key("a"))), BALLOT, SHELF
        )
        row = result["signatures"][0]
        self.assertEqual(row["authenticity"], "RECORDED_ONLY")
        self.assertIsNone(result["checked_with"])
        self.refused((result, row), "UNKNOWN", "CRYPTO_SIGNATURE_NOT_CHECKED")

    def test_threshold_and_aggregate_metadata_never_use_the_ordinary_adapter(self):
        for card_id in ("threshold-signature", "bls-aggregate"):
            with (
                self.subTest(card_id),
                mock.patch.object(
                    Accepting, "verify", side_effect=AssertionError("ordinary verifier called")
                ),
            ):
                result = assess(record(signature("a"), card_id=card_id), history(key("a")))
                row = result["signatures"][0]
                self.assertEqual(row["authenticity"], "RECORDED_ONLY")
                self.assertIsNone(result["checked_with"])
                self.refused((result, row), "UNKNOWN", "CRYPTO_SIGNATURE_SCHEME_UNSUPPORTED")

    def test_a_named_ed25519_card_requires_ed25519_metadata(self):
        result = assess(
            record(signature("a", algorithm="Ed448"), card_id="ed25519"),
            history(key("a", algorithm="Ed448")),
        )
        self.assertIsNone(result["checked_with"])
        self.refused((result, result["signatures"][0]), "NOT_MET", "CRYPTO_ALGORITHM_MISMATCH")

    def test_an_upper_bound_alone_does_not_establish_key_validity(self):
        result, row = self.one(time_evidence=None)
        self.assertEqual(row["authenticity"], "VERIFIED")
        self.assertEqual(row["key_state"], "UNKNOWN")
        self.assertIsNone(row["signing_window"])
        self.refused((result, row), "UNKNOWN", "CRYPTO_SIGNING_TIME_UNPROVEN")

    def test_a_record_for_another_signature_does_not_supply_its_signing_time(self):
        result, row = self.one(time_evidence=cases.support("time-b.json"))
        self.assertEqual(row["authenticity"], "VERIFIED")
        self.assertEqual(row["provenance"], "INVALID")
        self.refused((result, row), "NOT_MET", "CRYPTO_SIGNING_EVIDENCE_DIFFERS")

    def test_a_signing_window_that_crosses_rotation_leaves_key_validity_unknown(self):
        data = cases.signing_record("a", start="2026-05-01T00:00:00Z")
        root = self.tempdir()
        oc_testing.write_tree(root, {**cases.RECORDS, "range.json": data})
        found = self.one(
            event("REVOKED", "2026-05-15T00:00:00Z", "ROTATION"),
            shelf=Shelf(root), time_evidence={"path": "range.json", "digest": digest_bytes(data)},
        )  # fmt: skip
        self.assertEqual(found[1]["key_state"], "UNKNOWN")
        self.refused(found, "UNKNOWN", "CRYPTO_KEY_STATE_AT_SIGNING_UNKNOWN")

    def test_a_stale_signing_window_file_is_refused(self):
        root = self.tempdir()
        oc_testing.write_tree(root, {**cases.RECORDS, "time-a.json": b"changed"})
        self.refused(self.one(shelf=Shelf(root)), "NOT_MET", "CRYPTO_SUPPORT_CHANGED")

    def test_missing_key_history(self):
        result = assess(record(signature("a")), None)
        self.refused((result, result["signatures"][0]), "UNKNOWN", "CRYPTO_KEY_HISTORY_MISSING")
        self.assertIsNone(result["history_digest"])
        self.refused(self.one(keys=history(key("b"))), "UNKNOWN", "CRYPTO_KEY_HISTORY_MISSING")

    def test_key_state_at_signing(self):
        signed = "2026-06-01T12:00:00Z"
        later = "2026-07-01T00:00:00Z"
        for events, state, code in (
            ([event("REVOKED", signed, "ROTATION")], "REVOKED", "CRYPTO_KEY_REVOKED"),
            ([event("EXPIRES", signed)], "EXPIRED", "CRYPTO_KEY_EXPIRED"),
            ([event("COMPROMISED", signed)], "COMPROMISED", "CRYPTO_KEY_COMPROMISED"),
            ([event("COMPROMISED", None)], "UNKNOWN", "CRYPTO_EVENT_TIME_UNKNOWN"),
            ([event("REVOKED", None, "ROTATION")], "UNKNOWN", "CRYPTO_EVENT_TIME_UNKNOWN"),
            ([event("REVOKED", later, "COMPROMISE")], "UNKNOWN", "CRYPTO_EVENT_TIME_UNKNOWN"),
            ([event("REVOKED", later, "UNKNOWN")], "UNKNOWN", "CRYPTO_REVOCATION_CAUSE_UNKNOWN"),
            ([event("REVOKED", later)], "UNKNOWN", "CRYPTO_REVOCATION_CAUSE_UNKNOWN"),
        ):
            with self.subTest(state=state, events=events):
                found = self.one(*events)
                self.assertEqual(found[1]["key_state"], state)
                self.refused(found, "UNKNOWN" if state == "UNKNOWN" else "NOT_MET", code)

    def test_activation_and_rotation_boundary_for_exact_and_bounded_times(self):
        activation = cases.ACTIVE["at"]
        self.assertEqual(self.one(signed_by=activation)[1]["key_state"], "VALID")
        lower = "2026-05-01T00:00:00Z"
        upper = cases.SIGNING_TIME
        data = cases.signing_record("a", end=upper, start=lower)
        root = self.tempdir()
        oc_testing.write_tree(root, {**cases.RECORDS, "range.json": data})
        time_evidence = {"path": "range.json", "digest": digest_bytes(data)}
        for rotation, state in ((lower, "REVOKED"), (upper, "UNKNOWN")):
            with self.subTest(rotation=rotation):
                _, row = self.one(
                    event("REVOKED", rotation, "ROTATION"),
                    shelf=Shelf(root),
                    time_evidence=time_evidence,
                )
                self.assertEqual(row["key_state"], state)

    def test_events_after_signing_that_do_not_matter(self):
        for item in (
            event("REVOKED", "2026-07-01T00:00:00Z", "ROTATION"),
            event("EXPIRES", "2027-01-01T00:00:00Z"),
        ):
            self.assertEqual(self.one(item)[0]["requirement"]["state"], "MET")

    def test_a_signature_from_before_the_key(self):
        found = self.one(signed_by="2025-12-31T23:59:59Z")
        self.assertEqual(found[1]["key_state"], "NOT_YET_VALID")
        self.refused(found, "NOT_MET", "CRYPTO_KEY_NOT_YET_VALID")

    def test_the_signer_cannot_vouch_for_the_time(self):
        for changes in (
            {"time_basis": "SELF_ASSERTED"},
            {"time_basis": "NOT_RECORDED"},
            {"signed_by": None},
        ):
            self.refused(self.one(**changes), "UNKNOWN", "CRYPTO_SIGNING_TIME_UNPROVEN")

    def test_a_signature_later_than_the_history(self):
        found = self.one(signed_by="2026-12-02T00:00:00Z")
        self.refused(found, "UNKNOWN", "CRYPTO_HISTORY_ENDS_EARLY")

    def test_other_bytes_were_not_signed(self):
        pretty = json.dumps(json.loads(BALLOT), indent=2).encode()
        for presented, code in (
            (b"other", "CRYPTO_OBJECT_DIFFERS"),
            (pretty, "CRYPTO_SERIALIZATION_DIFFERS"),
        ):
            result, row = self.one(presented=presented)
            self.assertEqual(row["authenticity"], "RECORDED_ONLY")
            self.refused((result, row), "NOT_MET", code)
        self.refused(self.one(presented=None), "UNKNOWN", "CRYPTO_OBJECT_NOT_CHECKED")

    def test_failed_signatures(self):
        self.refused(self.one(accepts=""), "NOT_MET", "CRYPTO_RECORD_CONFLICT")
        self.refused(
            self.one(recorded_outcome="INVALID", value=None),
            "NOT_MET",
            "CRYPTO_SIGNATURE_FAILED",
        )
        self.refused(self.one(algorithm="Ed448"), "NOT_MET", "CRYPTO_ALGORITHM_MISMATCH")

    def test_a_check_that_contradicts_the_record_is_not_accepted(self):
        found = self.one(recorded_outcome="INVALID")
        self.assertEqual(found[1]["authenticity"], "VERIFIED")
        self.refused(found, "UNKNOWN", "CRYPTO_RECORD_CONFLICT")

    def test_purpose(self):
        other = history(key("a", purposes=["release"]))
        self.refused(self.one(keys=other), "NOT_MET", "CRYPTO_PURPOSE_NOT_PERMITTED")
        silent = history(key("a", purposes=None))
        self.refused(self.one(keys=silent), "UNKNOWN", "CRYPTO_PURPOSE_UNKNOWN")

    def test_supporting_files(self):
        self.refused(self.one(support=None), "UNKNOWN", "CRYPTO_SUPPORT_NOT_RECORDED")
        self.refused(self.one(shelf=Shelf()), "UNKNOWN", "CRYPTO_SUPPORT_NOT_CHECKED")
        empty = Shelf(self.tempdir())
        self.refused(self.one(shelf=empty), "UNKNOWN", "CRYPTO_SUPPORT_MISSING")
        root = self.tempdir()
        oc_testing.write_tree(root, {**cases.RECORDS, "keys.txt": b"edited"})
        self.refused(self.one(shelf=Shelf(root)), "NOT_MET", "CRYPTO_SUPPORT_CHANGED")
        # The roster is a supporting file too.
        oc_testing.write_tree(root, {**cases.RECORDS, "roster.txt": b"edited"})
        found = self.one(shelf=Shelf(root))
        self.assertEqual(found[1]["holder"], "UNKNOWN")
        self.refused(found, "NOT_MET", "CRYPTO_SUPPORT_CHANGED")

    def test_a_key_is_not_a_person(self):
        result, row = self.one(keys=history(key("a", holder=None)))
        self.assertEqual(row["holder"], "UNKNOWN")
        self.assertIn("CRYPTO_HOLDER_UNKNOWN", row["reason_codes"])
        self.assertEqual(result["requirement"]["state"], "MET")

    def test_one_key_counts_once(self):
        twice = record(signature("a"), signature("a", signature_id="again"), required=2)
        result = assess(twice, history(key("a")))
        self.assertEqual(result["requirement"], {"required": 2, "accepted": 1, "state": "NOT_MET"})
        self.assertIn("CRYPTO_KEY_REPEATED", result["signatures"][1]["reason_codes"])

    def test_a_second_name_cannot_hide_a_compromise(self):
        renamed = {**key("a"), "key_id": "key-other"}
        broken = key("a", event("COMPROMISED", "2026-02-01T00:00:00Z"))
        self.assertReason("CRYPTO_HISTORY_INVALID", KeyHistory, history(broken, renamed))

    def test_unknown_rule_primitive_or_specification(self):
        keys = history(key("a"))
        for document, code in (
            (record(signature("a"), required=None), "CRYPTO_RULE_UNKNOWN"),
            (record(signature("a"), card_id=None), "CRYPTO_PRIMITIVE_UNKNOWN"),
            (record(signature("a"), specification=None), "CRYPTO_SPECIFICATION_UNKNOWN"),
        ):
            result = assess(document, keys)
            self.assertEqual(result["requirement"]["state"], "UNKNOWN")
            self.assertIn(code, result["reason_codes"])

    def test_unusable_records(self):
        keys = history(key("a"))
        for code, document in (
            ("CRYPTO_REFERENCE_UNKNOWN", record(card_id="no-such-primitive")),
            ("CRYPTO_REFERENCE_UNKNOWN", record(card_id="differential-privacy")),
            ("DUPLICATE_ID", record(signature("a"), signature("a"))),
            ("SCHEMA_INVALID", record(signature("a", value="abc"))),
            ("SCHEMA_INVALID", {**record(), "private_key": "00"}),
        ):
            self.assertReason(code, assess, document, keys)

    def test_unusable_histories(self):
        early = "2025-01-01T00:00:00Z"
        for changed in (
            key("a", event("EXPIRES", early)),
            key("a", cases.ACTIVE),
            key("a", event("EXPIRES", "2027-01-01T00:00:00Z", "ROTATION")),
            key("a", event("REVOKED", "2027-01-01T00:00:00Z", "ROTATION")),
            key("a", public_key="00"),
            key("a", public_key="000"),
        ):
            self.assertReason("CRYPTO_HISTORY_INVALID", KeyHistory, history(changed))
        self.assertReason("DUPLICATE_ID", KeyHistory, history(key("a"), key("a")))
        with_secret = history({**key("a"), "private_key": "00"})
        self.assertReason("SCHEMA_INVALID", KeyHistory, with_secret)


class Library(oc_testing.Case):
    """The adapter is tested against a stand-in module. No real vector is approved yet."""

    def modules(self, accept):
        class InvalidSignature(Exception):
            pass

        class Key:
            @staticmethod
            def from_public_bytes(data):
                if len(data) != 32:
                    raise ValueError
                return Key()

            def verify(self, signature, message):
                if (signature, message) != accept:
                    raise InvalidSignature

        top = types.ModuleType("cryptography")
        top.__version__ = "stand-in"
        errors = types.ModuleType("cryptography.exceptions")
        errors.InvalidSignature = InvalidSignature
        path = "cryptography.hazmat.primitives.asymmetric.ed25519"
        keys = types.ModuleType(path)
        keys.Ed25519PublicKey = Key
        found = {"cryptography": top, "cryptography.exceptions": errors, path: keys}
        for name in ("hazmat", "hazmat.primitives", "hazmat.primitives.asymmetric"):
            found[f"cryptography.{name}"] = types.ModuleType(f"cryptography.{name}")
        return mock.patch.dict(sys.modules, found)

    def test_results_of_the_library_are_passed_on(self):
        with self.modules((b"signature", b"message")):
            checker = library.installed()
            self.assertEqual(checker.version, "stand-in")
            key = bytes(32)
            self.assertTrue(checker.verify("Ed25519", key, b"message", b"signature"))
            self.assertFalse(checker.verify("Ed25519", key, b"signature", b"message"))
            self.assertFalse(checker.verify("Ed25519", b"short", b"message", b"signature"))
            with self.assertRaises(ValueError):
                checker.verify("Ed448", key, b"message", b"signature")

    def test_without_the_library_nothing_is_verified(self):
        with mock.patch.dict(sys.modules, {"cryptography": None}):
            self.assertIsNone(library.installed())


class Proofs(oc_testing.Case):
    def found(self, name, state, code, shelf=SHELF, **changes):
        result = assess_proof(proof(**changes), shelf)
        self.assertEqual(result[name], state)
        self.assertIn(code, result["reason_codes"])
        self.assertEqual(result["claim_truth"], "NOT_ESTABLISHED")
        self.assertEqual(result["implementation_conformance"], "NOT_ESTABLISHED")

    def test_a_complete_record_is_still_only_a_record(self):
        result = assess_proof(proof(), SHELF)
        self.assertEqual(result["outcome"], "RECORDED_VALID")
        self.assertEqual(
            (result["statement"], result["setup"], result["disclosure"]),
            ("MATCHES", "DOCUMENTED", "CLAIMED_PRIVATE"),
        )
        self.assertEqual(result["reason_codes"], ["CRYPTO_PROOF_NOT_CHECKED"])

    def test_statement(self):
        other = digest_bytes(b"a weaker statement")
        self.found("statement", "DIFFERS", "CRYPTO_STATEMENT_DIFFERS", checked_statement=other)
        for name in ("checked_statement", "verification_key"):
            self.found("statement", "UNKNOWN", "CRYPTO_STATEMENT_UNKNOWN", **{name: None})

    def test_setup_needs_a_record(self):
        bare = {"kind": "TRUSTED", "support": None}
        self.found("setup", "UNKNOWN", "CRYPTO_SETUP_UNKNOWN", setup=bare)
        self.found("setup", "UNKNOWN", "CRYPTO_SETUP_UNKNOWN", shelf=Shelf())
        clear = {"kind": "TRANSPARENT", "support": cases.support("setup.txt")}
        result = assess_proof(proof(card_id="stark", setup=clear), SHELF)
        self.assertEqual(result["setup"], "NOT_NEEDED")

    def test_catalog_setup_requirements_apply_to_the_documented_constructions(self):
        transparent = {"kind": "TRANSPARENT", "support": cases.support("setup.txt")}
        for card_id in ("kzg-commitment", "snark"):
            with self.subTest(card_id):
                self.found(
                    "setup", "CONFLICT", "CRYPTO_SETUP_CONFLICT", card_id=card_id, setup=transparent
                )
        self.found("setup", "CONFLICT", "CRYPTO_SETUP_CONFLICT", card_id="stark")

    def test_a_privacy_claim_is_flagged_for_the_documented_stark_library(self):
        self.found(
            "disclosure", "MAY_DISCLOSE", "CRYPTO_DISCLOSURE_UNSUPPORTED", card_id="stark",
            setup={"kind": "TRANSPARENT", "support": cases.support("setup.txt")},
        )  # fmt: skip

    def test_disclosure(self):
        self.found(
            "disclosure", "MAY_DISCLOSE", "CRYPTO_MAY_DISCLOSE", zero_knowledge="NOT_PROVIDED"
        )
        self.found("disclosure", "UNKNOWN", "CRYPTO_DISCLOSURE_UNKNOWN", zero_knowledge="UNKNOWN")
        self.found("disclosure", "UNKNOWN", "CRYPTO_DISCLOSURE_UNKNOWN", private_witness=None)
        result = assess_proof(proof(private_witness=False, zero_knowledge="NOT_PROVIDED"), SHELF)
        self.assertEqual(result["disclosure"], "NOT_PRIVATE")

    def test_outcome(self):
        self.found("outcome", "RECORDED_INVALID", "CRYPTO_PROOF_FAILED", recorded_outcome="INVALID")
        self.found("outcome", "UNKNOWN", "CRYPTO_SUPPORT_NOT_RECORDED", support=None)
        self.found("provenance", "MATCHES", "CRYPTO_LIBRARY_UNKNOWN", library=None)


class Privacy(oc_testing.Case):
    def found(self, state, code, *releases, use="publication", **changes):
        releases = releases or (release("r", number("0.5")),)
        result = assess_privacy(privacy(*releases, **changes), use, SHELF)
        self.assertEqual(result["parameters"], state)
        self.assertIn(code, result["reason_codes"])
        self.assertNotEqual(result["use"], "PERMITTED")
        return result

    def test_a_complete_statement(self):
        result = assess_privacy(
            privacy(release("a", number("0.5"), "1/1000000"), release("b", number("0.25"))),
            "publication",
            SHELF,
        )
        self.assertEqual((result["parameters"], result["use"]), ("COMPLETE", "PERMITTED"))
        self.assertEqual(result["total"], {"epsilon": number("0.75"), "delta": "0.000001"})
        self.assertEqual(result["implementation_conformance"], "NOT_ESTABLISHED")
        self.assertEqual(result["data_authorization"], "NOT_ESTABLISHED")

    def test_each_missing_parameter_is_named(self):
        for name, changes in (
            ("mechanism", {"card_id": None}),
            ("model", {"model": "UNKNOWN"}),
            ("unit", {"unit": None}),
            ("neighbours", {"neighbours": None}),
            ("contribution_bound", {"contribution_bound": None}),
            ("flip_probability", {"card_id": "randomized-response"}),
            ("releases", {"releases": []}),
            ("epsilon", {"releases": [release("r", None)]}),
            ("delta", {"releases": [release("r", number("1"), None)]}),
            (
                "accounting",
                {
                    "accounting": None,
                    "releases": [release("r", number("1")), release("s", number("1"))],
                },
            ),
        ):
            with self.subTest(name):
                result = self.found("INCOMPLETE", "CRYPTO_PRIVACY_INCOMPLETE", **changes)
                self.assertEqual(result["missing"], [name])

    def test_unlisted_releases_leave_the_loss_open(self):
        for state in ("EXIST", "UNKNOWN"):
            self.found("INCOMPLETE", "CRYPTO_RELEASES_UNLISTED", other_releases=state)

    def test_null_epsilon_inside_a_number_or_logarithm_is_missing(self):
        for form in ("NUMBER", "LN"):
            unknown = {"form": form, "value": None}
            result = self.found(
                "INCOMPLETE", "CRYPTO_PRIVACY_INCOMPLETE", release("r", unknown),
                card_id="randomized-response", flip_probability="1/4",
            )  # fmt: skip
            self.assertEqual(result["missing"], ["epsilon"])
            self.assertIsNone(result["total"])
            published = self.found(
                "INCOMPLETE", "CRYPTO_PRIVACY_INCOMPLETE",
                total={"epsilon": unknown, "delta": "0"},
            )  # fmt: skip
            self.assertEqual(published["missing"], ["epsilon"])
            self.assertEqual(published["total"]["epsilon"]["value"], "0.5")

    def test_an_understated_total(self):
        two = (release("a", number("0.5")), release("b", number("0.5"), "0.1"))
        for epsilon, delta in ((number("0.9"), "0.1"), (number("1"), "0")):
            total = {"epsilon": epsilon, "delta": delta}
            self.found("INCONSISTENT", "CRYPTO_PRIVACY_UNDERSTATED", *two, total=total)
        total = {"epsilon": number("1"), "delta": "0.1"}
        self.assertEqual(assess_privacy(privacy(*two, total=total))["parameters"], "COMPLETE")

    def test_randomized_response(self):
        def state(epsilon):
            document = privacy(
                release("r", epsilon),
                card_id="randomized-response",
                model="LOCAL",
                flip_probability="1/4",
            )
            return assess_privacy(document, "publication", SHELF)["parameters"]

        self.assertEqual(state(ln("3")), "COMPLETE")
        self.assertEqual(state(number("1.0987")), "COMPLETE")
        # ln 3 is 1.09861..., so this rounds a limit down.
        self.assertEqual(state(number("1.0986")), "INCONSISTENT")
        self.assertEqual(state(ln("2")), "INCONSISTENT")

    def test_logarithms_add_up_exactly(self):
        result = assess_privacy(privacy(release("a", ln("3")), release("b", ln("7"))))
        self.assertEqual(result["total"]["epsilon"], ln("21"))
        self.found(
            "INCOMPLETE",
            "CRYPTO_PRIVACY_TOTAL_UNRESOLVED",
            release("a", ln("3")),
            release("b", number("1")),
        )

    def test_several_reports_of_one_person_add_up(self):
        def state(epsilon, reports):
            document = privacy(
                release("r", epsilon),
                card_id="randomized-response",
                flip_probability="1/4",
                contribution_bound=reports,
            )
            return assess_privacy(document, "publication", SHELF)["parameters"]

        self.assertEqual(state(ln("3"), 5), "INCONSISTENT")
        self.assertEqual(state(ln("243"), 5), "COMPLETE")
        # Too many for exact powers: 1000 ln 3 is 1098.61...
        self.assertEqual(state(number("1098"), 1000), "INCONSISTENT")
        self.assertEqual(state(number("1099"), 1000), "COMPLETE")
        self.assertEqual(state(ln("3"), 10**15), "INCONSISTENT")

    def test_only_privacy_primitives(self):
        document = privacy(release("r", number("1")), card_id="snark")
        self.assertReason("CRYPTO_REFERENCE_UNKNOWN", assess_privacy, document)

    def test_values_out_of_range(self):
        code = "CRYPTO_PRIVACY_OUT_OF_RANGE"
        halves = (release("r", number("0.1"), "0.6"), release("s", number("0.1"), "0.6"))
        self.found("INCONSISTENT", code, *halves)
        self.found("INCONSISTENT", code, release("r", number("1"), "1"))
        self.found("INCONSISTENT", code, release("r", ln("1/2")))
        for flip in ("0", "0.6", "1"):
            self.found("INCONSISTENT", code, flip_probability=flip)

    def test_use(self):
        result = self.found("COMPLETE", "CRYPTO_USE_NOT_PERMITTED", use="advertising")
        self.assertEqual(result["use"], "NOT_PERMITTED")
        self.found("COMPLETE", "CRYPTO_USE_UNKNOWN", permitted_uses=None)
        self.found("COMPLETE", "CRYPTO_USE_UNKNOWN", use=None)
        self.found("COMPLETE", "CRYPTO_SUPPORT_NOT_RECORDED", support=None)

    def test_a_release_listed_twice(self):
        twice = privacy(release("r", number("1")), release("r", number("1")))
        self.assertReason("DUPLICATE_ID", assess_privacy, twice)


class Vectors(oc_testing.Case):
    def found(self, use, conformance, *codes, shelf=SHELF, **changes):
        result = assess_vectors(vectors(**{"run": run(), **changes}), shelf)
        self.assertEqual((result["use"], result["conformance"]), (use, conformance))
        self.assertEqual(result["reason_codes"], sorted(codes))
        self.assertEqual(result["security"], "NOT_ESTABLISHED")

    def test_admitted_and_passed(self):
        self.found("ADMITTED", "VECTORS_PASSED")

    def test_vectors_that_may_not_be_used(self):
        shown = {"licence": None, "support": None}
        for name, value, use, code in (
            ("rights", {"state": "UNKNOWN", **shown}, "UNKNOWN", "RIGHTS_UNKNOWN"),
            ("rights", {"state": "GRANTED", **shown}, "UNKNOWN", "RIGHTS_UNKNOWN"),
            (
                "rights",
                {**vectors()["rights"], "licence": None},
                "UNKNOWN",
                "RIGHTS_UNKNOWN",
            ),
            ("rights", {"state": "DENIED", **shown}, "REFUSED", "RIGHTS_DENIED"),
            (
                "approval",
                {"state": "PENDING", "support": None},
                "UNKNOWN",
                "CRYPTO_APPROVAL_PENDING",
            ),
            (
                "approval",
                {"state": "APPROVED", "support": None},
                "UNKNOWN",
                "CRYPTO_APPROVAL_PENDING",
            ),
            (
                "approval",
                {"state": "REFUSED", "support": None},
                "REFUSED",
                "CRYPTO_APPROVAL_REFUSED",
            ),
            ("private_material", "PRESENT", "REFUSED", "CRYPTO_PRIVATE_MATERIAL"),
            ("private_material", "UNKNOWN", "UNKNOWN", "CRYPTO_PRIVATE_MATERIAL"),
            ("specification", None, "UNKNOWN", "CRYPTO_SPECIFICATION_UNKNOWN"),
        ):
            with self.subTest(name=name, value=value):
                self.found(use, "UNKNOWN", code, **{name: value})

    def test_runs_that_show_less_than_they_seem_to(self):
        other = {"name": "Invented specification", "revision": "fixture 2"}
        for changed, state, code in (
            (None, "UNKNOWN", "CRYPTO_RUN_MISSING"),
            (run(0), "UNKNOWN", "CRYPTO_RUN_INCOMPLETE"),
            (run(skipped=1), "UNKNOWN", "CRYPTO_RUN_INCOMPLETE"),
            (run(failed=1), "VECTORS_FAILED", "CRYPTO_VECTORS_FAILED"),
            (run(library=None), "UNKNOWN", "CRYPTO_LIBRARY_UNKNOWN"),
            (run(specification=None), "UNKNOWN", "CRYPTO_SPECIFICATION_UNKNOWN"),
            (run(specification=other), "NOT_COMPARABLE", "CRYPTO_SPECIFICATION_DIFFERS"),
            (run(input_format=None), "UNKNOWN", "CRYPTO_FORMAT_UNKNOWN"),
            (run(input_format="Base64"), "NOT_COMPARABLE", "CRYPTO_FORMAT_DIFFERS"),
            (run(support=None), "UNKNOWN", "CRYPTO_SUPPORT_NOT_RECORDED"),
        ):
            with self.subTest(code=code):
                self.found("ADMITTED", state, code, run=changed)


class CommandLine(oc_testing.Case):
    def call(self, *args):
        return oc_testing.run_cli("crypto", *map(str, args))

    def test_catalog(self):
        code, shown = self.call("cards")
        self.assertEqual((code, len(shown["cards"])), (0, len(catalog().cards)))
        code, shown = self.call("card", "stark")
        self.assertEqual((code, shown["card"]["card_id"]), (0, "stark"))
        self.assertEqual(self.call("compare", "snark", "stark")[0], 0)
        code, shown = self.call("compare", "ml-kem", "ml-dsa")
        self.assertEqual(code, 0)
        self.assertEqual(
            {entry["source"]["revision"] for entry in shown["sources"]},
            {"git:636dfadc70ce26f2473870570bfd9ec352806b1d"},
        )

    def test_signatures(self):
        # The values are invented, so an installed library refuses them and
        # without one they stay unchecked. Neither can succeed.
        for checker, expected in ((None, 4), (Accepting(), 3), (Accepting("a", "b"), 3)):
            with mock.patch("oc.crypto.commands.installed", return_value=checker):
                code, shown = self.call(
                    "signatures",
                    FIXTURE / "signatures.json",
                    "--history",
                    FIXTURE / "history.json",
                    "--object",
                    FIXTURE / "ballot.json",
                    "--records",
                    FIXTURE / "records",
                )
            self.assertEqual(code, expected)
            self.assertEqual(shown["signatures"][1]["key_state"], "REVOKED")

    def test_other_readers(self):
        records = ("--records", FIXTURE / "records")
        use = ("--use", "publication")
        for name, file, extra, expected in (
            ("privacy", "privacy.json", (*records, *use), 0),
            ("privacy", "privacy.json", use, 4),
            ("privacy", "privacy.json", (*records, "--use", "advertising"), 3),
            ("privacy", "privacy-incomplete.json", (*records, *use), 4),
            ("privacy", "privacy-unknown-epsilon.json", (*records, *use), 4),
            ("proof", "proof-other-statement.json", records, 3),
            ("proof", "proof-contradictory-setup.json", records, 3),
            ("vectors", "vectors-unverified-rights.json", records, 4),
        ):
            with self.subTest(file=file, expected=expected):
                self.assertEqual(self.call(name, FIXTURE / file, *extra)[0], expected)
