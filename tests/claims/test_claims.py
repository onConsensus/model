import copy
import unittest
from fractions import Fraction
from typing import Any

from claims import graphs
from claims.graphs import (
    AS_OF,
    CLAIM_ID,
    FAR,
    T1,
    T2,
    claim,
    decide,
    evidence,
    people,
    policy,
    reader,
    reviewed,
    source,
    supported,
)
from claims.graphs import (
    DocumentedGraph as Graph,
)
from oc.claims.graph import ClaimLog
from oc.claims.numbers import agrees
from oc.claims.reasons import ClaimsReason as R
from oc.claims.trace import RecordedClaims
from oc.core.errors import Reason
from oc.core.interfaces import ClaimStore
from oc.core.schema import validate
from oc_testing import FIXTURES, Case, read_tree, run_cli


class Tracing(Case):
    def trace(self, graph: Graph, ledger: Any = None, as_of: str = AS_OF, **options: Any) -> Any:
        claim_id = options.pop("claim_id", CLAIM_ID)
        found = reader(graph, ledger, **options).trace(claim_id, as_of)
        validate(found, "v1/claims/trace.schema.json")
        return found

    def assertGaps(self, trace: Any, *codes: str) -> None:
        self.assertEqual(set(trace["gaps"]), {str(code) for code in codes})
        self.assertEqual(trace["status"], "NO_DECISION" if codes else "ANSWERED")

    def outcomes(self, trace: Any) -> dict[str, str]:
        return {
            check["check"].removeprefix("claim-"): check["outcome"] for check in trace["checks"]
        }


class States(Tracing):
    def test_a_complete_claim(self) -> None:
        graph = supported()
        trace = self.trace(graph, reviewed(graph))
        self.assertGaps(trace)
        self.assertEqual(trace["outcome"], "supported")
        self.assertEqual(
            trace["states"],
            {
                "evidence": "REPRODUCED",
                "review": "REVIEWED",
                "approval": "EDITOR",
                "publication": "UNPUBLISHED",
                "dispute": "NONE",
            },
        )
        self.assertEqual(len(trace["checks"]), 10)
        self.assertEqual(trace, self.trace(graph, reviewed(graph)))

    def test_evidence_ladder(self) -> None:
        graph = Graph().claim(sources=[])
        self.assertEqual(self.trace(graph)["states"]["evidence"], "PROPOSED")
        graph = Graph().claim()
        trace = self.trace(graph)
        self.assertEqual(trace["states"]["evidence"], "SOURCED")
        self.assertEqual(trace["outcome"], "insufficient_evidence")
        self.assertIn(Reason.EVIDENCE_MISSING.value, trace["gaps"])
        graph.evidence("run-a").link("run-a", "supports", CLAIM_ID)
        trace = self.trace(graph)
        self.assertEqual(trace["states"]["evidence"], "SUPPORTED")
        self.assertGaps(trace, R.CLAIMS_NOT_REPRODUCED, R.CLAIMS_REVIEW_PENDING)
        self.assertEqual(self.outcomes(trace)["replication"], "UNKNOWN")

    def test_publication_and_signature_prove_nothing(self) -> None:
        graph = Graph().claim()
        before = self.trace(graph)
        graph.add(
            "publication",
            T1,
            claim=graph.digests[CLAIM_ID],
            source=source("article", "publication"),
            signed=True,
            state="published",
        )
        after = self.trace(graph)
        self.assertEqual(after["states"]["publication"], "PUBLISHED")
        for key in ("checks", "gaps", "outcome", "status"):
            self.assertEqual(before[key], after[key])
        # Nor can a publication stand in for a measurement.
        graph = supported()
        graph.evidence("article", source=source("article", "publication"))
        graph.link("article", "supports", CLAIM_ID)
        trace = self.trace(graph, reviewed(graph))
        self.assertGaps(trace, Reason.AUTHORITY_UNPROVEN)

    def test_editorial_approval_is_not_review_or_replication(self) -> None:
        graph = supported()
        ledger = people().contribution("author", "author", digest=graph.digests[CLAIM_ID])
        decide(ledger, "owner", "editorial_acceptance", graph.digests[CLAIM_ID])
        trace = self.trace(graph, ledger)
        self.assertEqual(trace["states"]["approval"], "EDITOR")
        self.assertEqual(trace["states"]["review"], "UNREVIEWED")
        self.assertGaps(trace, R.CLAIMS_REVIEW_PENDING, R.CLAIMS_REPRODUCTION_NOT_CONFIRMED)

    def test_approval_of_a_draft_does_not_cover_the_next_revision(self) -> None:
        graph = supported()
        ledger = reviewed(graph)
        first = graph.digests[CLAIM_ID]
        graph.claim(at=T2, revision=2, previous_revision=first, statement="Changed statement.")
        self.assertEqual(self.trace(graph, ledger, T1)["status"], "ANSWERED")
        trace = self.trace(graph, ledger)
        self.assertEqual(trace["states"]["approval"], "NONE")
        self.assertEqual(trace["states"]["review"], "UNREVIEWED")
        self.assertEqual(trace["states"]["evidence"], "SOURCED")

    def test_hypothesis_is_never_an_answer(self) -> None:
        graph = supported(nature="hypothesis")
        self.assertGaps(self.trace(graph, reviewed(graph)), R.CLAIMS_STILL_HYPOTHESIS)


class Evidence(Tracing):
    def faults(self, claim_changes: dict[str, Any], evidence_changes: dict[str, Any]) -> Any:
        graph = Graph().claim(**claim_changes).evidence("run-a", **evidence_changes)
        graph.evidence("run-b", **evidence_changes)
        graph.link("run-a", "supports", CLAIM_ID).link("run-b", "reproduces", "run-a")
        trace = self.trace(graph, reviewed(graph))
        return set(trace["gaps"]) - {R.CLAIMS_NOT_REPRODUCED.value}

    def test_a_simulation_is_not_field_performance(self) -> None:
        self.assertEqual(self.faults({"setting": "field"}, {}), {R.CLAIMS_SETTING_PROMOTED})

    def test_scope(self) -> None:
        violated = [{"assumption_id": "a", "statement": "x", "state": "violated"}]
        for changes, found, code in (
            ({"population_id": "all-networks"}, {}, R.CLAIMS_POPULATION_MISMATCH),
            ({"assumptions": violated}, {}, R.CLAIMS_ASSUMPTION_VIOLATED),
            ({}, {"controls": "failed"}, R.CLAIMS_CONTROL_FAILED),
            ({}, {"controls": "not_run"}, R.CLAIMS_CONTROL_NOT_RUN),
            ({}, {"finding": "inconclusive"}, R.CLAIMS_FINDING_NOT_POSITIVE),
            ({}, {"valid_until": T2}, Reason.EVIDENCE_STALE),
            ({"valid_until": T2}, {}, Reason.EVIDENCE_STALE),
            ({"valid_from": "2026-06-01T00:00:00Z"}, {}, R.CLAIMS_NOT_YET_VALID),
        ):
            with self.subTest(code=code):
                self.assertEqual(self.faults(changes, found), {code.value})

    def test_numbers(self) -> None:
        measured = evidence("x")["measurement"]
        stated = claim()["object"]
        for changes, found, code in (
            ({"denominator": None}, {}, R.CLAIMS_DENOMINATOR_MISSING),
            ({"denominator": {"value": 50, "of": "x"}}, {}, R.CLAIMS_DENOMINATOR_MISMATCH),
            ({}, {"measurement": None}, R.CLAIMS_MEASUREMENT_MISSING),
            (
                {},
                {"measurement": measured | {"denominator": None}},
                R.CLAIMS_DENOMINATOR_MISSING,
            ),
            (
                {},
                {"measurement": measured | {"unit": "ratio", "value": "0.95"}},
                R.CLAIMS_UNIT_MISMATCH,
            ),
            ({"object": stated | {"unit": None}}, {}, R.CLAIMS_UNIT_MISMATCH),
            ({}, {"measurement": measured | {"numerator": 37}}, R.CLAIMS_VALUE_MISMATCH),
            ({"object": stated | {"value": "96"}}, {}, R.CLAIMS_VALUE_MISMATCH),
            ({"object": stated | {"value": "95.1"}}, {}, R.CLAIMS_VALUE_MISMATCH),
            ({"object": stated | {"value": "most"}}, {}, R.CLAIMS_VALUE_INVALID),
            (
                {"object": stated | {"value": "130"}, "uncertainty": None},
                {},
                R.CLAIMS_VALUE_INVALID,
            ),
            ({"nature": "estimate", "uncertainty": None}, {}, R.CLAIMS_UNCERTAINTY_MISSING),
            (
                {"uncertainty": {"lower": "96", "upper": "99", "method": "x"}},
                {},
                R.CLAIMS_UNCERTAINTY_INVALID,
            ),
        ):
            with self.subTest(code=code, changes=changes):
                self.assertEqual(self.faults(changes, found), {code.value})

    def test_rounding(self) -> None:
        for stated, measured, expected in (
            ("33.3", Fraction(100, 3), True),
            ("33.4", Fraction(100, 3), False),
            ("33", Fraction(100, 3), True),
            ("33.30", Fraction(100, 3), False),
            ("-0.5", Fraction(-1, 2), True),
        ):
            self.assertEqual(agrees(stated, measured), expected, stated)

    def test_rights(self) -> None:
        hidden = source("run-a", path="closed/run-a.json")
        graph = Graph().claim().evidence("run-a", source=hidden)
        graph.link("run-a", "supports", CLAIM_ID)
        trace = self.trace(graph)
        self.assertTrue(trace["withheld"])
        self.assertEqual(trace["supporting"], [])
        self.assertIn(Reason.RIGHTS_DENIED.value, trace["gaps"])
        self.assertNotIn("closed", str(trace))
        self.assertNotIn("run-a", str(trace["supporting"]))


class Replication(Tracing):
    def test_equal_digests_are_two_packages_but_not_independence(self) -> None:
        graph = supported()
        trace = self.trace(graph, reviewed(graph))
        (first,), (second,) = trace["supporting"], trace["reproducing"]
        self.assertEqual(first["result_digest"], second["result_digest"])
        self.assertNotEqual(first["package_id"], second["package_id"])
        for shared in ("operator_ref", "run_id", "package_id"):
            with self.subTest(shared=shared):
                graph = Graph().claim().evidence("run-a")
                same = {shared: evidence("run-a")[shared]}
                if shared == "package_id":
                    same["result_digest"] = "sha256:" + "0" * 64
                graph.evidence("run-b", **same)
                graph.link("run-a", "supports", CLAIM_ID).link("run-b", "reproduces", "run-a")
                self.assertGaps(
                    self.trace(graph, reviewed(graph)),
                    R.CLAIMS_NOT_REPRODUCED,
                    R.CLAIMS_REPRODUCTION_NOT_INDEPENDENT,
                )

    def test_two_supporting_packages_show_a_shared_result(self) -> None:
        graph = supported().link("run-b", "supports", CLAIM_ID)
        found = {e["evidence_id"]: e["same_result_as"] for e in self.trace(graph)["supporting"]}
        self.assertEqual(found, {"run-a": ["run-b"], "run-b": ["run-a"]})

    def test_one_result_cannot_be_recorded_twice(self) -> None:
        again = {key: evidence("run-a")[key] for key in ("package_id", "run_id")}
        self.assertReason(Reason.DUPLICATE_ID, supported().evidence, "run-z", **again)

    def test_a_failed_replication_disputes_the_claim(self) -> None:
        graph = Graph().claim().evidence("run-a").evidence("run-b", finding="negative")
        graph.link("run-a", "supports", CLAIM_ID).link("run-b", "reproduces", "run-a")
        ledger = reviewed(graph)
        trace = self.trace(graph, ledger)
        self.assertEqual(trace["outcome"], "disputed")
        self.assertEqual([e["evidence_id"] for e in trace["contradicting"]], ["run-b"])
        settled = decide(ledger, "owner", "dispute_resolution", graph.digests[CLAIM_ID], T2)
        graph.status(CLAIM_ID, "resolved", T2, settled)
        trace = self.trace(graph, ledger)
        self.assertGaps(trace, R.CLAIMS_NOT_REPRODUCED)
        self.assertEqual([e["evidence_id"] for e in trace["contradicting"]], ["run-b"])

    def test_a_reproduction_of_something_else(self) -> None:
        graph = Graph().claim().evidence("run-a").evidence("run-b", setting="testbed")
        graph.link("run-a", "supports", CLAIM_ID).link("run-b", "reproduces", "run-a")
        self.assertGaps(self.trace(graph, reviewed(graph)), R.CLAIMS_NOT_REPRODUCED)


class Disputes(Tracing):
    def test_conflicting_sources(self) -> None:
        graph = supported()
        ledger = reviewed(graph)
        graph.evidence("run-c", T1, finding="negative", controls="failed")
        graph.link("run-c", "contradicts", CLAIM_ID, T1)
        trace = self.trace(graph, ledger)
        self.assertEqual((trace["status"], trace["outcome"]), ("NO_DECISION", "disputed"))
        self.assertGaps(trace, R.CLAIMS_CONTRADICTED, Reason.CLAIM_DISPUTED)
        (shown,) = trace["contradicting"]
        self.assertEqual((shown["finding"], shown["controls"]), ("negative", "failed"))
        # Withdrawing the counter-evidence does not settle the matter by itself.
        graph.status("run-c", "retracted", T1)
        self.assertEqual(self.trace(graph, ledger)["outcome"], "disputed")

        self.assertEqual(self.trace(graph, ledger)["states"]["review"], "REVIEWED")
        graph.status(CLAIM_ID, "resolved", T1)
        self.assertEqual(self.trace(graph, ledger)["outcome"], "disputed")
        settled = decide(ledger, "owner", "dispute_resolution", graph.digests[CLAIM_ID], T1)
        graph.status(CLAIM_ID, "resolved", T1, settled)
        self.assertEqual(self.trace(graph, ledger)["outcome"], "supported")
        # A new objection in the same second opens it again.
        graph.evidence("run-d", T1, finding="negative")
        graph.link("run-d", "disputes", CLAIM_ID, T1)
        self.assertEqual(self.trace(graph, ledger)["outcome"], "disputed")

    def test_hidden_counter_evidence_still_disputes(self) -> None:
        graph = supported()
        graph.evidence("run-c", finding="negative", source=source("run-c", path="closed/c.json"))
        graph.link("run-c", "contradicts", CLAIM_ID)
        trace = self.trace(graph, reviewed(graph))
        self.assertEqual((trace["outcome"], trace["withheld"]), ("disputed", True))
        self.assertEqual(trace["contradicting"], [])

    def test_retraction_needs_a_person(self) -> None:
        graph = supported()
        ledger = reviewed(graph)
        graph.status(CLAIM_ID, "retracted", T1)
        trace = self.trace(graph, ledger)
        self.assertGaps(trace, Reason.CLAIM_DISPUTED, R.CLAIMS_RETRACTION_NOT_CONFIRMED)
        decision = decide(ledger, "owner", "claim_retraction", graph.digests[CLAIM_ID], T2)
        graph.status(CLAIM_ID, "retracted", T2, decision)
        trace = self.trace(graph, ledger)
        self.assertEqual((trace["outcome"], trace["states"]["dispute"]), ("retracted", "RETRACTED"))
        settled = decide(ledger, "owner", "dispute_resolution", graph.digests[CLAIM_ID], T2)
        graph.status(CLAIM_ID, "resolved", T2, settled)
        self.assertEqual(self.trace(graph, ledger)["outcome"], "retracted")

    def test_unsound_evidence_no_longer_supports(self) -> None:
        graph = supported()
        ledger = reviewed(graph)
        graph.status("run-a", "retracted", T1)
        self.assertGaps(self.trace(graph, ledger), R.CLAIMS_EVIDENCE_UNSOUND)


class Derivation(Tracing):
    def derived(self, **changes: Any) -> Graph:
        return supported().claim("derived", **changes).link("derived", "derived_from", CLAIM_ID)

    def test_a_derived_claim_rests_on_its_ancestors(self) -> None:
        graph = self.derived()
        ledger = reviewed(graph, CLAIM_ID, "derived")
        self.assertGaps(self.trace(graph, ledger, claim_id="derived"))
        graph.status(CLAIM_ID, "disputed", T2)
        trace = self.trace(graph, ledger, claim_id="derived")
        self.assertGaps(trace, R.CLAIMS_ANCESTOR_UNSOUND)
        self.assertEqual(self.trace(graph, ledger, T1, claim_id="derived")["status"], "ANSWERED")

    def test_derivation_cannot_promote_the_setting(self) -> None:
        graph = self.derived(setting="field")
        trace = self.trace(graph, reviewed(graph, CLAIM_ID, "derived"), claim_id="derived")
        self.assertGaps(trace, R.CLAIMS_SETTING_PROMOTED)

    def test_a_revised_ancestor_is_unsound(self) -> None:
        graph = self.derived()
        old = graph.digests[CLAIM_ID]
        graph.claim(at=T2, revision=2, previous_revision=old, statement="Changed.")
        trace = self.trace(graph, claim_id="derived")
        self.assertIn(R.CLAIMS_ANCESTOR_UNSOUND.value, trace["gaps"])

    def test_cycles_are_refused(self) -> None:
        graph = self.derived().claim("third").link("third", "derived_from", "derived")
        self.assertReason(R.CLAIMS_CYCLE, graph.link, CLAIM_ID, "derived_from", "third")
        # A new revision does not make circular reasoning acceptable.
        old = graph.digests[CLAIM_ID]
        graph.claim(at=T1, revision=2, previous_revision=old)
        self.assertReason(R.CLAIMS_CYCLE, graph.link, CLAIM_ID, "derived_from", "third", T1)

    def test_supersession(self) -> None:
        graph = supported().claim("better").link("better", "supersedes", CLAIM_ID)
        trace = self.trace(graph, reviewed(graph))
        self.assertGaps(trace, R.CLAIMS_SUPERSEDED)
        self.assertEqual(trace["related_claims"][0]["claim_id"], "better")
        self.assertReason(R.CLAIMS_CYCLE, graph.link, CLAIM_ID, "supersedes", "better")


class History(Tracing):
    def test_an_old_query_gives_the_old_view(self) -> None:
        graph = supported()
        ledger = reviewed(graph)
        old = self.trace(graph, ledger, T1)
        graph.evidence("run-c", T2, finding="negative")
        graph.link("run-c", "contradicts", CLAIM_ID, T2)
        graph.claim(at=T2, revision=2, previous_revision=graph.digests[CLAIM_ID], statement="New.")
        ledger.person("newcomer", "scientific_reviewer", at=T2)
        self.assertEqual(self.trace(graph, ledger, T1), old)
        self.assertNotEqual(self.trace(graph, ledger)["revision_digest"], old["revision_digest"])
        self.assertReason(
            Reason.CLAIM_UNKNOWN, reader(graph).trace, CLAIM_ID, "2025-12-31T00:00:00Z"
        )

    def test_revisions_are_immutable_and_ordered(self) -> None:
        graph = supported()
        first = graph.digests[CLAIM_ID]
        for changes in (
            {"revision": 1, "statement": "Rewritten."},
            {"revision": 3, "previous_revision": first},
            {"revision": 2, "previous_revision": None},
            {"revision": 2, "previous_revision": "sha256:" + "0" * 64},
        ):
            self.assertReason(R.CLAIMS_REVISION_INVALID, graph.claim, **changes)
        changed = copy.deepcopy(graph.document)
        changed["entries"][0]["body"]["statement"] = "Rewritten."
        self.assertReason(R.CLAIMS_LOG_BROKEN, ClaimLog, changed)

    def test_edges_join_only_fitting_nodes(self) -> None:
        graph = supported().claim("other")
        for first, relation, last in (
            (CLAIM_ID, "supports", "other"),
            ("run-a", "derived_from", CLAIM_ID),
            ("run-a", "reproduces", "run-a"),
            ("run-a", "supports", "run-b"),
        ):
            self.assertReason(R.CLAIMS_EDGE_INVALID, graph.link, first, relation, last)
        graph.digests["missing"] = "sha256:" + "0" * 64
        self.assertReason(R.CLAIMS_REFERENCE_UNKNOWN, graph.link, "missing", "supports", CLAIM_ID)
        foreign = source("run-x") | {"project": "another-project"}
        self.assertReason(R.CLAIMS_REFERENCE_UNKNOWN, graph.evidence, "run-x", source=foreign)


class Interface(Tracing):
    def test_claim_store(self) -> None:
        graph = supported()
        store = RecordedClaims(reader(graph), "record")
        self.assertIsInstance(store, ClaimStore)
        view = store.claim(CLAIM_ID, AS_OF)
        self.assertEqual((view.state, view.valid_until), ("active", FAR))
        self.assertEqual(view.support[0].source_id, "run-a")
        graph.status(CLAIM_ID, "disputed")
        self.assertEqual(
            RecordedClaims(reader(graph), "r").claim(CLAIM_ID, AS_OF).state, "disputed"
        )
        self.assertReason(Reason.CLAIM_UNKNOWN, store.claim, "unknown", AS_OF)

    def test_contradicting_sources(self) -> None:
        graph = supported()
        graph.evidence("run-c", T1, finding="negative")
        graph.link("run-c", "contradicts", CLAIM_ID, T1)
        found = reader(graph).contradicting_sources(source("run-a")["digest"], AS_OF)
        self.assertEqual(found, (source("run-c")["digest"],))
        self.assertEqual(
            reader(graph).contradicting_sources(source("run-a")["digest"], graphs.T0), ()
        )

    def test_without_a_policy_nothing_is_read(self) -> None:
        self.assertEqual(
            self.trace(supported(), document=policy() | {"scopes": []})["supporting"], []
        )

    def test_committed_fixtures(self) -> None:
        for name, files in graphs.committed().items():
            self.assertEqual(read_tree(FIXTURES / "claims" / name), files)

    def test_command_line(self) -> None:
        for name, expected in (("supported", (0, "supported")), ("disputed", (4, "disputed"))):
            arguments = ("claim", CLAIM_ID, str(FIXTURES / "claims" / name))
            code, output = run_cli(*arguments, "--as-of", AS_OF)
            self.assertEqual((code, output["outcome"]), expected)
            self.assertEqual(run_cli(*arguments, "--as-of", AS_OF), (code, output))


if __name__ == "__main__":
    unittest.main()
