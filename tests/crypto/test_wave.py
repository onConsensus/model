from __future__ import annotations

import copy
from dataclasses import replace
from unittest.mock import Mock, patch

import oc_testing
from crypto import cases, wave_cases
from oc.core.canonical import digest_bytes, load_file, pretty
from oc.core.cli import NO_DECISION, OK
from oc.core.contracts import SourceRef
from oc.core.interfaces import HumanDecision, RightsDecision, RightsResult
from oc.core.paths import line_span
from oc.crypto.access import EvidenceAccess, LocalSources
from oc.crypto.library import installed
from oc.crypto.profiles import Profiles, profiles
from oc.crypto.support import DATA, Shelf, catalog
from oc.crypto.vectors import execute_vectors, vector_subject
from oc.review.ledger import ReviewLedger
from oc.rights.policy import RightsPolicy
from rights import website

NOW = website.AS_OF
EXPIRY = "2026-02-01T00:00:00Z"
UNKNOWN_DIGEST = digest_bytes(b"invented other object")
GROTH = "groth16@annotation-v1"
STARK = "winterfell@registered-v1"
FIXTURE = oc_testing.FIXTURES / "crypto" / "wave"


def encode(document):
    return pretty(document).encode()


def ref(name, data, **changes):
    return SourceRef.from_dict(
        {
            "source_id": name,
            "project": "onconsensus",
            "kind": "dataset",
            "repository": "onConsensus/synthetic",
            "revision": "fixture:crypto-wave",
            "path": name + ".json",
            "digest": digest_bytes(data),
            "sensitivity": "public",
        }
        | changes
    )


def authorized(*, result=RightsResult.ALLOW, revision=UNKNOWN_DIGEST, expires=EXPIRY):
    policy = Mock()
    policy.evaluate.return_value = RightsDecision(result, revision, UNKNOWN_DIGEST, expires=expires)
    return policy


class ProfilesTest(oc_testing.Case):
    def setUp(self):
        self.found = profiles()

    def claim(self, **changes):
        return {
            "schema_version": "1.0",
            "profile_digest": self.found.digest,
            "profile": GROTH,
            "property": "knowledge_soundness",
            "threat_model": "computational-relation",
            "assumptions": ["relation-binding", "circuit-crs", "groth16-model"],
        } | changes

    def test_synthetic_reasoning_exercises(self):
        for case in load_file(FIXTURE / "exercises.json")["cases"]:
            with self.subTest(case=case["case_id"]):
                request = self.claim(assumptions=[])
                for key in ("profile", "property", "threat_model"):
                    request[key] = case[key]
                self.assertEqual(self.found.assess(request)["state"], case["expected"])
                self.assertTrue(case["rationale"])

    def test_properties_and_profiles_remain_separate(self):
        compare = self.found.compare(GROTH, STARK)
        left = compare["left"]
        self.assertEqual(left["setup"], "circuit_specific")
        self.assertEqual(compare["right"]["setup"], "transparent")
        self.assertEqual(left["properties"]["completeness"]["status"], "DOCUMENTATION_GAP")
        self.assertEqual(left["properties"]["knowledge_soundness"]["status"], "CONDITIONAL")
        self.assertEqual(
            compare["right"]["properties"]["zero_knowledge"]["status"], "OUTSIDE_SCOPE"
        )
        self.assertEqual(compare["quantitative"]["reason"], "MEASUREMENTS_MISSING")
        for other in (
            "kzg@deneb-fulu-v1",
            "winterfell-fri@registered-v1",
            "groth16-instance-aggregation@bellperson-f76d759",
        ):
            self.assertEqual(
                self.found.compare(GROTH, other)["quantitative"]["state"], "INCOMPARABLE"
            )

    def test_scope_and_transitive_assumptions(self):
        for changes, reason in [
            ({"threat_model": "different"}, "THREAT_MODEL_MISMATCH"),
            ({"profile": "groth16@annotation-v0"}, "PROFILE_REVISION_MISMATCH"),
            ({"profile_digest": UNKNOWN_DIGEST}, "PROFILE_REVISION_MISMATCH"),
            ({"profile": "new-thing@v1"}, "PROFILE_UNKNOWN"),
            ({"assumptions": ["groth16-model"]}, "MISSING_ASSUMPTIONS"),
            ({"assumptions": ["unknown-id"]}, "UNRECOGNIZED_ASSUMPTIONS"),
            ({"property": "security"}, "PROPERTY_OUTSIDE_SCOPE"),
            ({}, "SOURCE_ACCESS_UNAVAILABLE"),
        ]:
            with self.subTest(changes=changes):
                self.assertEqual(self.found.assess(self.claim(**changes))["reason"], reason)

    def test_fails_closed_before_source_reads(self):
        resolver = Mock()
        for result, revision, expiry, reason in [
            (RightsResult.DENY, UNKNOWN_DIGEST, EXPIRY, "RIGHTS_DENIED"),
            (RightsResult.UNKNOWN, UNKNOWN_DIGEST, EXPIRY, "RIGHTS_UNKNOWN"),
            (RightsResult.ALLOW, self.found.digest, EXPIRY, "RIGHTS_UNKNOWN"),
            (RightsResult.ALLOW, UNKNOWN_DIGEST, NOW, "RIGHTS_UNKNOWN"),
        ]:
            with self.subTest(reason=reason, result=result):
                policy = authorized(result=result, revision=revision, expires=expiry)
                access = EvidenceAccess(policy, resolver, "operator", NOW, UNKNOWN_DIGEST)
                self.assertEqual(self.found.assess(self.claim(), access)["reason"], reason)
        resolver.read.assert_not_called()

    def test_synthetic_verified_citations_even_with_shared_document(self):
        data = b"synthetic first line\nsynthetic constraint\n"
        source = ref("src.synthetic-claim", data, kind="publication")
        locator = {
            "start_line": 2,
            "end_line": 2,
            "span_digest": digest_bytes(line_span(data, 2, 2)),
        }
        citation = {"source_id": source.source_id, "locator": locator}
        # A local synthetic register with an exact one-line annotation.
        from oc.systems.catalog import Catalog
        from oc.systems.evidence import Register

        register = Register(
            {
                "schema_version": "1.0",
                "register_version": "synthetic-crypto",
                "sources": [
                    {
                        "source": source.to_dict(),
                        "edition": "v1",
                        "title": "Synthetic",
                        "role": "PRIMARY",
                    }
                ],
                "works": [],
            }
        )
        catalog_for_test = Catalog(
            {
                "schema_version": "1.0",
                "catalog_version": "synthetic-crypto",
                "taxonomy": [],
                "cards": [],
                "distinctions": [],
                "observations": [],
                "implementations": [],
            },
            register,
        )
        document = load_file(DATA / "profiles.json")
        row = copy.deepcopy(
            next(item for item in document["profiles"] if item["profile_id"] == "groth16")
        )
        row.update(
            card_id=None, depends_on=[], citations=[citation], assumptions=["relation-binding"]
        )
        row["properties"] = {
            "knowledge_soundness": {
                "status": "CONDITIONAL",
                "statement": "Invented scoped claim",
                "assumptions": ["relation-binding"],
                "citations": [citation],
            }
        }
        found = Profiles(
            {
                "schema_version": "1.0",
                "evidence_digest": register.digest,
                "profiles": [row],
                "assumptions": [
                    {
                        "assumption_id": "relation-binding",
                        "statement": "Invented assumption",
                        "depends_on": [],
                        "citations": [citation],
                    },
                ],
            },
            catalog_for_test,
        )
        request = self.claim(profile_digest=found.digest, assumptions=["relation-binding"])
        resolver = Mock()
        resolver.read.return_value = data
        rights = authorized()
        access = EvidenceAccess(rights, resolver, "operator", NOW, UNKNOWN_DIGEST)
        result = found.assess(request, access)
        self.assertEqual(result["state"], "DOCUMENTED_CONDITIONAL")
        self.assertEqual(result["security"], "NOT_ESTABLISHED")
        self.assertEqual(len(result["verified_sources"]), 1)
        self.assertEqual(rights.evaluate.call_count, 2)
        resolver.read.assert_called_once_with(source)

        rights.evaluate.side_effect = [
            RightsDecision(RightsResult.ALLOW, UNKNOWN_DIGEST, UNKNOWN_DIGEST),
            RightsDecision(RightsResult.DENY, UNKNOWN_DIGEST, UNKNOWN_DIGEST),
        ]
        resolver.reset_mock()
        self.assertEqual(found.assess(request, access)["reason"], "RIGHTS_DENIED")
        resolver.read.assert_not_called()
        rights.evaluate.side_effect = None
        resolver.read.return_value = b"changed content"
        self.assertEqual(found.assess(request, access)["reason"], "DIGEST_MISMATCH")
        resolver.read.return_value = data
        locator["span_digest"] = UNKNOWN_DIGEST
        stale = Profiles(
            {
                "schema_version": "1.0",
                "evidence_digest": register.digest,
                "profiles": [row],
                "assumptions": [
                    {
                        "assumption_id": "relation-binding",
                        "statement": "Invented",
                        "depends_on": [],
                        "citations": [citation],
                    },
                ],
            },
            catalog_for_test,
        )
        request["profile_digest"] = stale.digest
        self.assertEqual(stale.assess(request, access)["reason"], "DIGEST_MISMATCH")

    def test_cycles_and_stale_register(self):
        doc = load_file(DATA / "profiles.json")
        for section in ("profiles", "assumptions"):
            changed = copy.deepcopy(doc)
            first = changed[section][0]
            key = first.get("assumption_id") or f"{first['profile_id']}@{first['revision']}"
            first["depends_on"].append(key)
            self.assertReason("SCHEMA_INVALID", Profiles, changed, catalog())
        doc["evidence_digest"] = UNKNOWN_DIGEST
        self.assertReason("DIGEST_MISMATCH", Profiles, doc, catalog())

    def test_recorded_measurements_require_matched_scope(self):
        scope = {
            "relation_digest": UNKNOWN_DIGEST,
            "public_inputs_digest": UNKNOWN_DIGEST,
            "environment_digest": UNKNOWN_DIGEST,
            "security_scope_digest": UNKNOWN_DIGEST,
            "wire_scope": "proof_only",
            "timing_scope": "decode_and_verify",
            "setup_accounting": "excluded_for_all",
            "timing_statistic": "median",
            "repetitions": 10,
        }
        base = {
            "schema_version": "1.0",
            "profile_digest": self.found.digest,
            "threat_model": "computational-relation",
            "scope": scope,
            "synthetic": True,
            "implementation_digest": UNKNOWN_DIGEST,
            "parameters_digest": UNKNOWN_DIGEST,
            "proof_bytes": 100,
            "verifier_ns": 200,
        }
        a = encode(base | {"profile": GROTH})
        root = self.tempdir()
        access = EvidenceAccess(authorized(), LocalSources(root), "operator", NOW, UNKNOWN_DIGEST)
        for changes, expected in [
            ({}, "REPORTED"),
            ({"scope": scope | {"wire_scope": "proof_and_public_inputs"}}, "INCOMPARABLE"),
            ({"profile_digest": UNKNOWN_DIGEST}, "INCOMPARABLE"),
            ({"synthetic": False}, "INCOMPARABLE"),
            ({"verifier_ns": -1}, "UNKNOWN"),
        ]:
            with self.subTest(changes=changes):
                b = encode(base | {"profile": STARK, "proof_bytes": 500} | changes)
                oc_testing.write_tree(
                    root, {"onConsensus/synthetic/a.json": a, "onConsensus/synthetic/b.json": b}
                )
                compared = self.found.compare(
                    GROTH, STARK, access=access, measurements=(ref("a", a), ref("b", b))
                )
                self.assertEqual(compared["quantitative"]["state"], expected)
                if expected == "REPORTED":
                    self.assertEqual(compared["quantitative"]["right"]["proof_bytes"], 500)
                    self.assertFalse(compared["quantitative"]["independently_reproduced"])

    def test_cli_profiles_and_comparison(self):
        code, result = oc_testing.run_cli("crypto", "profiles", GROTH)
        self.assertEqual(code, OK)
        self.assertEqual(result["profiles"][0]["profile"], GROTH)
        code, result = oc_testing.run_cli("crypto", "proof-compare", GROTH, STARK)
        self.assertEqual(code, OK)
        self.assertEqual(result["quantitative"]["state"], "UNKNOWN")


class VectorsTest(oc_testing.Case):
    def setUp(self):
        self.root = self.tempdir()
        self.resolver = Mock()
        self.resolver.read.side_effect = LocalSources(self.root).read
        self.policy = authorized()
        self.reviews = Mock()
        self.reviews.decisions.side_effect = lambda digest, at: (
            HumanDecision(
                UNKNOWN_DIGEST, digest, "rights_grant", "release_owner", "fixture-owner", at, EXPIRY
            ),
        )
        self.access = EvidenceAccess(
            self.policy, self.resolver, "operator", NOW, UNKNOWN_DIGEST, self.reviews
        )
        self.shelf = Shelf(self.root / "records")

    def bundle(self, corpus, *, algorithm="sha256", approval=None, **changes):
        data = encode(corpus)
        ed = algorithm == "ed25519"
        source = ref("vectors", data)
        record = cases.vectors(
            None,
            card_id="ed25519" if ed else "hash",
            source=source.to_dict(),
            specification={"name": "RFC 8032 / Ed25519", "revision": "2017-01"}
            if ed
            else {"name": "FIPS 180-4", "revision": "2015-08"},
            input_format=f"{algorithm}-raw-hex-v1",
            **changes,
        )
        receipt = encode(
            {
                "schema_version": "1.0",
                "purpose": "offline_public_vector_verification",
                "subject_digest": vector_subject(record),
                "policy_revision": self.access.revision,
                "audience": self.access.audience,
                "issued_at": NOW,
                "expires": EXPIRY,
            }
            | (approval or {})
        )
        record["approval"]["support"] = {"path": "approval.json", "digest": digest_bytes(receipt)}
        oc_testing.write_tree(
            self.root,
            {
                "onConsensus/synthetic/vectors.json": data,
                "records/approval.json": receipt,
                "records/licence.txt": cases.RECORDS["licence.txt"],
                "set.json": encode(record),
            },
        )
        return record

    def test_sha256_known_answers_and_exact_bytes(self):
        corpus = load_file(FIXTURE / "sha256.json")
        request = self.bundle(corpus)
        result = execute_vectors(request, self.shelf, self.access)
        self.assertEqual(result["state"], "PASSED")
        self.assertEqual(result["passed"], 3)
        self.assertEqual(result["security"], "NOT_ESTABLISHED")
        self.assertNotIn("message_hex", str(result))
        self.assertEqual(execute_vectors(request, self.shelf, self.access), result)
        corpus["cases"][1]["message_hex"] = corpus["cases"][2]["message_hex"]
        self.assertEqual(
            execute_vectors(self.bundle(corpus), self.shelf, self.access)["state"], "FAILED"
        )

    def test_refusal_precedes_payload_access(self):
        for approval in [
            {"subject_digest": UNKNOWN_DIGEST},
            {"audience": "editor"},
            {"policy_revision": digest_bytes(b"other policy")},
            {"expires": NOW},
            {"issued_at": EXPIRY},
        ]:
            with self.subTest(approval=approval):
                record = self.bundle(wave_cases.SHA_VECTORS, approval=approval)
                self.assertEqual(
                    execute_vectors(record, self.shelf, self.access)["reason"],
                    "VECTOR_APPROVAL_SCOPE_OR_TIME",
                )
        record = self.bundle(wave_cases.SHA_VECTORS, private_material="PRESENT")
        self.assertEqual(execute_vectors(record, self.shelf, self.access)["state"], "REFUSED")
        record = self.bundle(wave_cases.SHA_VECTORS)
        record["source"]["revision"] = "fixture:stale"
        self.assertEqual(
            execute_vectors(record, self.shelf, self.access)["reason"],
            "VECTOR_APPROVAL_SCOPE_OR_TIME",
        )
        record = self.bundle(wave_cases.SHA_VECTORS)
        for status, reason in (
            (RightsResult.DENY, "RIGHTS_DENIED"),
            (RightsResult.UNKNOWN, "RIGHTS_UNKNOWN"),
        ):
            access = replace(self.access, policy=authorized(result=status))
            self.assertEqual(execute_vectors(record, self.shelf, access)["reason"], reason)
        self.resolver.read.assert_not_called()

    def test_unconfirmed_or_stale_owner_grant_never_opens_payload(self):
        record = self.bundle(wave_cases.SHA_VECTORS)
        digest = record["approval"]["support"]["digest"]
        active = HumanDecision(
            UNKNOWN_DIGEST, digest, "rights_grant", "release_owner", "fixture-owner", NOW, EXPIRY
        )
        self.reviews.decisions.side_effect = None
        for receipts in (
            (),
            (replace(active, role="editor"),),
            (replace(active, expires=NOW),),
            (replace(active, subject_digest=UNKNOWN_DIGEST),),
        ):
            with self.subTest(receipts=receipts):
                self.reviews.decisions.return_value = receipts
                report = execute_vectors(record, self.shelf, self.access)
                self.assertEqual(report["reason"], "AUTHORITY_UNPROVEN")
        self.resolver.read.assert_not_called()

    def test_tampered_and_malformed_corpus(self):
        record = self.bundle(wave_cases.SHA_VECTORS)
        file = self.root / "onConsensus/synthetic/vectors.json"
        file.write_bytes(b"changed")
        self.assertEqual(
            execute_vectors(record, self.shelf, self.access)["reason"], "DIGEST_MISMATCH"
        )
        file.unlink()
        file.symlink_to(self.root / "set.json")
        self.assertEqual(execute_vectors(record, self.shelf, self.access)["reason"], "PATH_ESCAPE")
        file.unlink()
        case = copy.deepcopy(wave_cases.SHA_VECTORS["cases"][0])
        for extra, code in [
            ([case | {"private_key": "do not log"}], "SCHEMA_INVALID"),
            ([case | {"message_hex": "0a 0d"}], "SCHEMA_INVALID"),
            ([case | {"message_hex": "f"}], "SCHEMA_INVALID"),
            ([case, case | {"message_hex": "00"}], "DUPLICATE_ID"),
        ]:
            with self.subTest(code=code):
                record = self.bundle({"schema_version": "1.0", "cases": extra})
                report = execute_vectors(record, self.shelf, self.access)
                self.assertEqual(report["reason"], code)
                self.assertNotIn("do not log", str(report))

    def test_ed25519_verifier_gets_exact_bytes_and_errors_are_sanitized(self):
        corpus = load_file(FIXTURE / "ed25519-negative.json")
        record = self.bundle(corpus, algorithm="ed25519")
        self.assertEqual(
            execute_vectors(record, self.shelf, self.access)["reason"], "VECTOR_BACKEND_UNAVAILABLE"
        )
        self.resolver.read.assert_not_called()
        verifier = Mock(name="test-verifier")
        verifier.name, verifier.version = "test", "1"
        verifier.algorithms = {"Ed25519"}
        verifier.verify.return_value = False
        self.assertEqual(
            execute_vectors(record, self.shelf, self.access, verifier)["state"], "PASSED"
        )
        verifier.verify.assert_called_once_with(
            "Ed25519", b"\xaf" * 32, b"OC\r\n\x00\xff", b"\xbf" * 64
        )
        verifier.verify.return_value = True
        self.assertEqual(
            execute_vectors(record, self.shelf, self.access, verifier)["state"], "FAILED"
        )
        verifier.verify.side_effect = ValueError("provider detail with input")
        report = execute_vectors(record, self.shelf, self.access, verifier)
        self.assertEqual(report["reason"], "VECTOR_BACKEND_ERROR")
        self.assertNotIn("provider detail", str(report))

    def test_optional_native_ed25519_rejects_invented_signature(self):
        verifier = installed()
        if verifier is None:
            self.skipTest("cryptography is optional")
        record = self.bundle(load_file(FIXTURE / "ed25519-negative.json"), algorithm="ed25519")
        report = execute_vectors(record, self.shelf, self.access, verifier)
        self.assertEqual(report["state"], "PASSED")
        self.assertEqual(report["library"]["name"], "cryptography")

    def test_cli_real_rights_ledger_permits_only_confirmed_purpose(self):
        document = website.policy()
        document["scopes"] = [
            {
                "repository": "onConsensus/synthetic",
                "revisions": ["fixture:crypto-wave"],
                "min_sensitivity": "public",
                "rules": [website.rule("vectors", ["vectors.json"], "mit")],
                "spans": [],
            }
        ]
        ledger = website.confirmations(document)
        policy = RightsPolicy(document, ReviewLedger(ledger.document))
        self.access = replace(self.access, revision=policy.revision)
        record = self.bundle(load_file(FIXTURE / "sha256.json"))
        receipt = record["approval"]["support"]["digest"]
        oc_testing.write_tree(self.root, {"policy.json": encode(document)})
        ledger.subject(receipt, NOW, "rights_grant")
        ledger.decide("fixture-owner", "rights_grant", NOW, subject_digest=receipt)
        oc_testing.write_tree(self.root, {"reviews.json": encode(ledger.document)})
        command = [
            "crypto",
            "verify-vectors",
            str(self.root / "set.json"),
            "--records",
            str(self.root / "records"),
            "--sources",
            str(self.root),
            "--policy",
            str(self.root / "policy.json"),
            "--policy-revision",
            policy.revision,
            "--as-of",
            NOW,
            "--audience",
            "operator",
        ]
        with patch("oc.crypto.commands.installed", return_value=None):
            code, report = oc_testing.run_cli(*command)
            self.assertEqual((code, report["reason"]), (NO_DECISION, "AUTHORITY_UNPROVEN"))
            code, report = oc_testing.run_cli(
                *command, "--reviews", str(self.root / "reviews.json")
            )
            self.assertEqual((code, report["state"]), (OK, "PASSED"))
