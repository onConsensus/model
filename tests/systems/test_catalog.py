import copy

import oc_testing
from oc.core.canonical import digest_bytes, digest_object, load_file, pretty
from oc.core.contracts import Task
from oc.core.explain import explain
from oc.core.extensions import known_tools
from oc.core.offline import DirectoryResolver, RecordClaims, SnapshotPolicy
from oc.systems.catalog import (
    Catalog,
    catalog,
    compare,
    implementation_view,
    load_catalog,
    progress_conclusion,
)
from oc.systems.claims import claim_record, source_refs
from oc.systems.evidence import Register, verify
from oc.systems.process import questions
from systems import cases

FIXTURE = oc_testing.FIXTURES / "systems"
SETTING = {
    "fault_model": ["CRASH"],
    "progress_timing": ["PARTIAL_SYNCHRONY"],
    "membership": ["FIXED"],
    "quorum": ["MAJORITY"],
}


def synthetic(document=None, sources=None):
    return Catalog(document or cases.catalog(), Register(sources or cases.evidence()))


class Fixtures(oc_testing.Case):
    def test_committed_files_match_the_builder(self):
        self.assertEqual(oc_testing.read_tree(FIXTURE), cases.committed())

    def test_the_committed_catalog_loads(self):
        self.assertEqual(sorted(load_catalog(FIXTURE).cards), ["beacon", "lantern"])


class PackagedCatalog(oc_testing.Case):
    def test_required_cards_exist_and_differ(self):
        found = catalog()
        for pair in (
            ("crash-fault", "byzantine-fault"),
            ("inclusion", "finality"),
            ("process", "institution"),
            ("linearizable-read", "eventual-read"),
        ):
            with self.subTest(pair):
                result = compare(found, *pair)
                self.assertIn("definition", result["summary"]["DIFFERENT"])
                self.assertEqual(len(result["distinctions"]), 1)

    def test_every_facet_has_a_source_or_a_named_gap(self):
        for card in catalog().cards.values():
            for name, facet in card.facets.items():
                with self.subTest(card=card.card_id, facet=name):
                    self.assertNotEqual(bool(facet.citations), facet.gap is not None)

    def test_the_listed_protocols_are_covered(self):
        names = {card.card_id for card in catalog().cards.values() if card.kind == "protocol"}
        self.assertLessEqual(
            {
                "paxos", "multi-paxos", "raft", "viewstamped-replication", "zab", "pbft",
                "tendermint", "hotstuff", "sailfish", "nakamoto-work", "ouroboros", "casper-ffg",
                "egalitarian-paxos",
            },
            names,
        )  # fmt: skip

    def test_a_card_never_claims_that_onconsensus_runs_a_protocol(self):
        for card in catalog().cards.values():
            for name, facet in card.facets.items():
                with self.subTest(card=card.card_id, facet=name):
                    self.assertNotIn("onconsensus", (facet.statement or "").lower())
        self.assertReason(
            "SYSTEMS_NOT_AN_IMPLEMENTATION", implementation_view, catalog(), "impl.onconsensus"
        )

    def test_an_implementation_can_differ_from_the_published_mechanism(self):
        view = implementation_view(catalog(), "impl.etcd-raft")
        row = next(row for row in view["documented"] if row["facet"] == "membership")
        self.assertEqual(row["relation"], "DIFFERENT")
        self.assertEqual(view["conformance"], "NOT_ASSESSED")

    def test_questions_only_ask(self):
        for question in questions(list(catalog().cards.values())):
            self.assertEqual(question["kind"], "QUESTION")
            self.assertTrue(question["text"].endswith("?"))


class Refusals(oc_testing.Case):
    def refuse(self, code, change):
        document = cases.catalog()
        change(document)
        self.assertReason(code, synthetic, document)

    def test_unsupported_facets(self):
        def drop_citation(d):
            d["cards"][0]["facets"]["safety"]["citations"] = []

        def gap_with_statement(d):
            d["cards"][0]["facets"]["cost"]["statement"] = "Cheap."

        def value_in_a_gap(d):
            d["cards"][0]["facets"]["cost"]["values"] = ["CHEAP"]

        def invented_value(d):
            d["cards"][0]["facets"]["quorum"]["values"] = ["MOST_OF_THEM"]

        for change in (drop_citation, gap_with_statement, value_in_a_gap, invented_value):
            with self.subTest(change.__name__):
                self.refuse("SYSTEMS_FACET_UNSUPPORTED", change)

    def test_missing_facet(self):
        self.refuse(
            "SYSTEMS_FACET_MISSING", lambda d: d["cards"][0]["facets"].pop("failure_boundary")
        )

    def test_implementation_records(self):
        def other_facet(d):
            documented = d["implementations"][0]["documented"]
            documented["bogus"] = next(iter(documented.values()))

        self.refuse("SYSTEMS_FACET_MISSING", other_facet)
        self.refuse("DUPLICATE_ID", lambda d: d["implementations"].append(d["implementations"][0]))

    def test_unknown_source_and_card(self):
        def source(d):
            d["cards"][0]["facets"]["safety"]["citations"][0]["source_id"] = "src.other"

        self.refuse("SYSTEMS_SOURCE_UNKNOWN", source)
        self.refuse(
            "SYSTEMS_REFERENCE_UNKNOWN",
            lambda d: d["implementations"][0].update(mechanism="other"),
        )

    def test_duplicate_cards_and_taxonomy_loops(self):
        self.refuse("DUPLICATE_ID", lambda d: d["cards"].append(d["cards"][0]))
        self.refuse(
            "SYSTEMS_REFERENCE_UNKNOWN", lambda d: d["taxonomy"][0].update(parent="agreement")
        )


class Comparison(oc_testing.Case):
    def test_an_unknown_never_counts_as_the_same(self):
        document = cases.catalog()
        document["cards"][0]["facets"]["progress_timing"] = cases.gap()
        result = compare(synthetic(document), "lantern", "beacon")
        self.assertIn("progress_timing", result["summary"]["UNKNOWN"])
        self.assertNotIn("progress_timing", result["summary"]["SAME"])

    def test_statements_are_not_compared_as_text(self):
        result = compare(synthetic(), "lantern", "beacon")
        self.assertIn("safety", result["summary"]["NOT_COMPARABLE"])

    def test_different_kinds_are_refused(self):
        self.assertReason("SYSTEMS_KIND_MISMATCH", compare, catalog(), "raft", "finality")
        self.assertReason("SYSTEMS_CARD_UNKNOWN", compare, catalog(), "raft", "nothing")

    def test_variants_of_one_protocol_differ_in_their_quorum(self):
        result = compare(catalog(), "raft", "raft-joint")
        self.assertEqual(result["summary"]["DIFFERENT"], ["quorum"])


class Progress(oc_testing.Case):
    def test_all_assumptions_stated(self):
        result = progress_conclusion(synthetic().card("lantern"), SETTING)
        self.assertEqual((result["outcome"], result["reason_codes"]), ("CONDITIONAL", []))

    def test_unknown_timing_prevents_the_conclusion(self):
        found = synthetic()
        without = {k: v for k, v in SETTING.items() if k != "progress_timing"}
        for card, setting in (("beacon", SETTING), ("lantern", without)):
            with self.subTest(card):
                result = progress_conclusion(found.card(card), setting)
                self.assertEqual(result["outcome"], "UNKNOWN")
                self.assertEqual(result["reason_codes"], ["SYSTEMS_TIMING_UNKNOWN"])
                self.assertIsNone(result["guarantee"])

    def test_other_assumptions_differ(self):
        setting = SETTING | {"progress_timing": ["ASYNCHRONOUS"], "fault_model": ["BYZANTINE"]}
        result = progress_conclusion(synthetic().card("lantern"), setting)
        self.assertEqual(
            result["reason_codes"], ["SYSTEMS_ASSUMPTION_DIFFERS", "SYSTEMS_TIMING_NOT_MET"]
        )

    def test_cli_exit_code(self):
        code, _ = oc_testing.run_cli("systems", "progress", "raft")
        self.assertEqual(code, 4)


class Evidence(oc_testing.Case):
    def check(self, data):
        root = self.tempdir()
        if data is not None:
            oc_testing.write_tree(root, {"onConsensus/synthetic/handbook.md": data})
        found = synthetic()
        return [row["state"] for row in verify(found.sources, found.citations(), root)]

    def test_verified_changed_and_absent_are_distinct(self):
        self.assertEqual(self.check(cases.SOURCE), ["VERIFIED"])
        self.assertEqual(self.check(cases.SOURCE.replace(b"stop", b"halt")), ["CHANGED"])
        self.assertEqual(self.check(cases.SOURCE[:40]), ["CHANGED"])
        self.assertEqual(self.check(None), ["ABSENT"])

    def test_a_wrong_span_digest_is_noticed_in_an_unchanged_file(self):
        document = cases.catalog()
        locator = document["cards"][0]["facets"]["safety"]["citations"][0]["locator"]
        locator["start_line"] = locator["end_line"] = 1
        root = self.tempdir()
        oc_testing.write_tree(root, {"onConsensus/synthetic/handbook.md": cases.SOURCE})
        found = synthetic(document)
        self.assertEqual(verify(found.sources, found.citations(), root)[0]["state"], "CHANGED")

    def test_absent_checkouts_are_not_a_pass(self):
        code, output = oc_testing.run_cli("systems", "verify", str(self.tempdir()))
        self.assertEqual((code, list(output["summary"])), (4, ["ABSENT"]))


class Claims(oc_testing.Case):
    def test_core_can_explain_an_exported_card(self):
        found = synthetic()
        card = found.card("lantern")
        record = pretty(claim_record(card, "2027-01-01T00:00:00Z")).encode()
        refs = source_refs(found, card)
        claims = copy.deepcopy(refs[0]) | {
            "source_id": "claims",
            "kind": "claim_record",
            "path": "claims.json",
            "digest": digest_bytes(record),
        }
        policy = {
            "schema_version": "1.0",
            "project": "onconsensus",
            "rules": [
                {
                    "source_id": source_id,
                    "action": "retrieve_local",
                    "result": "ALLOW",
                    "expires": "2027-01-01T00:00:00Z",
                }
                for source_id in ("claims", "src.handbook")
            ],
        }
        root = self.tempdir()
        oc_testing.write_tree(
            root,
            {
                "claims.json": record,
                "handbook.md": cases.SOURCE,
                "policy.json": pretty(policy).encode(),
            },
        )
        task = Task.from_dict(
            load_file(oc_testing.FIXTURES / "core" / "supported" / "task.json")
            | {
                "subject": {"kind": "claim", "id": "lantern.safety"},
                "source_refs": [claims, *refs],
                "policy_revision": digest_object("policy_snapshot", policy),
            },
            known_tools=known_tools(),
        )
        receipt = explain(
            task,
            DirectoryResolver(root),
            SnapshotPolicy.load(root / "policy.json"),
            lambda reader: RecordClaims(task, reader),
        )
        self.assertEqual(receipt.status, "ANSWERED")
        self.assertEqual(receipt.assertions[0].basis, "STATED")

    def test_replay_gives_identical_output(self):
        first = oc_testing.run_cli("systems", "compare", "raft", "zab")
        self.assertEqual(first, oc_testing.run_cli("systems", "compare", "raft", "zab"))
