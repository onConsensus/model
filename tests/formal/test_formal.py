import json

import oc_testing
from formal import cases
from formal.cases import (
    LINE_1,
    LINE_2,
    assumption,
    dossier,
    evidence,
    obligation,
    record,
    statement,
    step,
)
from oc.claims.graph import ClaimLog, new_graph
from oc.claims.trace import ClaimGraph, Terms
from oc.core.canonical import digest_bytes
from oc.core.contracts import SourceRef
from oc.core.paths import line_span
from oc.core.schema import validate
from oc.formal.claims import dossier_export
from oc.formal.commands import library
from oc.formal.dossier import Dossier, with_pins
from oc.formal.probability import threshold_probability
from oc.formal.records import describe, enumerate_majorities, read
from oc.formal.review import review
from oc.systems.evidence import Register
from oc.systems.graph import extend

FIXTURE = oc_testing.FIXTURES / "formal"
SOURCES = Register(cases.register())


def sheet(document, without=()):
    result = review(Dossier(document, SOURCES), without)
    validate(result, "v1/formal/review.schema.json")
    return result


def rows(document, without=()):
    groups = sheet(document, without)["sheet"].values()
    return {row["statement_id"]: row for group in groups for row in group}


class Base(oc_testing.Case):
    def expect(self, row, state, *codes):
        self.assertEqual((row["state"], row["reason_codes"]), (state, sorted(codes)))

    def one(self, *args, **changes):
        """Review a dossier with a single statement and one run."""
        run = changes.pop("run", None)
        covers = changes.pop("covers", ())
        found = [] if run is None else [evidence("e", run, *covers)]
        if found:
            changes["evidence"] = ["e"]
        return rows(dossier([statement("s", *args, **changes)], evidence=found))["s"]


class ReviewCases(Base):
    """Cases that an independent reading of the code brought up."""

    def test_an_open_input_leaves_the_conclusion_open(self):
        cited = {"citations": LINE_1}
        lemma = statement("lemma", "CITED_THEOREM", **cited)
        vague = statement("lemma", "CITED_THEOREM", over=[("FORALL", "x", "vague")], **cited)
        result = statement("result", "CITED_THEOREM")
        resting = statement("result", "CITED_THEOREM", given=["lemma"], **cited)
        for document in (
            dossier([lemma, result], steps=[step("result", "lemma")],
                    obligations=[obligation("lemma")]),
            dossier([vague, result], steps=[step("result", "lemma")]),
            dossier([statement("lemma", "CONJECTURE"), resting]),
            dossier([statement("lemma", "CITED_THEOREM"), resting]),
        ):  # fmt: skip
            row = rows(document)["result"]
            self.expect(row, "OPEN", "FORMAL_INPUT_UNSUPPORTED")
            self.assertEqual(row["caused_by"], ["lemma"])

    def test_an_exception_counts_wherever_it_is_recorded(self):
        broken = record(outcome="VIOLATED")
        premise = assumption("reliable") | {"evidence": ["e"]}
        resting = statement("result", "CITED_THEOREM", citations=LINE_1, given=["reliable"])
        found = rows(dossier([premise, resting], evidence=[evidence("e", broken)]))
        self.expect(found["reliable"], "REJECTED", "FORMAL_EXCEPTION_WITNESSED")
        self.expect(found["result"], "OPEN", "FORMAL_INPUT_UNSUPPORTED")
        closed = obligation("s", state="DISCHARGED", evidence=["e"], citations=LINE_1)
        document = dossier(
            [statement("s", "CITED_THEOREM", citations=LINE_1)],
            evidence=[evidence("e", broken)],
            obligations=[closed],
        )
        self.expect(
            rows(document)["s"],
            "REJECTED",
            "FORMAL_EXCEPTION_WITNESSED",
            "FORMAL_OBLIGATION_OPEN",
        )
        self.assertEqual(sheet(document)["exceptions"][0]["statements"], ["s"])

    def test_runs_that_do_not_say_enough(self):
        over = [("FORALL", "x", "three")]
        row = self.one("CHECKED_INSTANCE", over=over, run=record(cases=None), covers=["three"])
        self.assertEqual(row["state"], "REJECTED")
        self.assertIn("FORMAL_CASES_UNKNOWN", row["reason_codes"])
        witness = {"size": 1, "smallest": None, "items": ["x"]}
        row = self.one("CHECKED_INSTANCE", over=over, run=record(witness=witness), covers=["three"])
        self.expect(row, "REJECTED", "FORMAL_RECORD_CONFLICT")

    def test_a_part_of_nothing_is_empty(self):
        document = dossier(
            [statement("s", "CITED_THEOREM", citations=LINE_1, over=[("FORALL", "x", "part")])],
            domains=[*cases.DOMAINS, cases.domain("part", of="none")],
        )
        self.expect(rows(document)["s"], "REJECTED", "FORMAL_VACUOUS_DOMAIN")

    def test_members_need_names(self):
        self.assertReason("FORMAL_VACUOUS_DOMAIN", enumerate_majorities, ["a", ""], ["a", "b", ""])


class Graph(Base):
    """A dossier in the claim graph."""

    AT, LATER, FAR = "2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z", "2027-01-01T00:00:00Z"

    def add(self, document, graph=None, at=AT):
        found = dossier_export(Dossier(document, SOURCES))
        return extend(graph or new_graph(), found, at, self.FAR)

    def claims(self, graph, at=AT):
        nodes = {n.body["predicate"]: n for n in ClaimLog(graph).claims(at)}
        return nodes, ClaimGraph(ClaimLog(graph), None, Terms(None, "sha256:" + "0" * 64))

    def test_a_conclusion_rests_on_its_inputs(self):
        graph, report = self.add(cases.chain())
        nodes, _ = self.claims(graph)
        edges = [e["body"] for e in graph["entries"] if e["kind"] == "edge"]
        self.assertEqual(
            [(e["relation"], e["source"], e["target"]) for e in edges],
            [("derived_from", nodes["result"].digest, nodes["lemma"].digest)],
        )
        # A stipulated statement is a condition, not a claim.
        self.assertEqual(sorted(nodes), ["lemma", "result", "unrelated"])
        given = nodes["result"].body["assumptions"]
        self.assertEqual([a["assumption_id"] for a in given], ["reliable"])
        self.assertEqual(nodes["result"].body["nature"], "theorem")

    def test_a_changed_input_revises_what_rests_on_it(self):
        graph, _ = self.add(cases.chain())
        document = cases.chain()
        lemma = next(s for s in document["statements"] if s["statement_id"] == "lemma")
        lemma["text"] = "Invented lemma, worded better"
        # Read again and pinned, so nothing about the result itself is different.
        document = with_pins(document)
        graph, report = self.add(document, graph, self.LATER)
        self.assertEqual(report["revised"], ["formal.case.lemma", "formal.case.result"])
        self.assertEqual(report["disputed"], [])
        log = ClaimLog(graph)
        below, above = (log.current(f"formal.case.{n}", self.LATER) for n in ("lemma", "result"))
        links = log.out_of(above, self.LATER, "derived_from")
        self.assertEqual([link.target for link in links], [below])
        self.assertEqual(self.add(document, graph, self.LATER)[0], graph)

    def test_a_changed_assumption_puts_the_conclusion_in_dispute(self):
        graph, _ = self.add(cases.chain())
        graph, report = self.add(cases.changed(), graph, self.LATER)
        self.assertEqual(report["disputed"], ["formal.case.lemma", "formal.case.result"])
        self.assertEqual(report["unchanged"], ["formal.case.unrelated"])

    def test_checks_keep_their_bounds(self):
        graph, report = self.add(cases.membership())
        nodes, reader = self.claims(graph)
        self.assertEqual(nodes["one-more"].body["population_id"], "case.p12")
        self.assertEqual(nodes["one-more"].body["nature"], "observation")
        # The exception is visible although nobody is named who ran the check.
        self.assertEqual(reader.trace("formal.case.two-more", self.AT)["outcome"], "disputed")
        self.assertIn(
            {"item": "formal.case.a", "reason_code": "FORMAL_OPERATOR_UNKNOWN"}, report["omitted"]
        )
        self.assertFalse([e for e in graph["entries"] if e["kind"] == "evidence"])


class Fixtures(Base):
    def test_committed_files_match_the_builder(self):
        self.assertEqual(oc_testing.read_tree(FIXTURE), cases.committed())

    def test_replay_is_identical(self):
        self.assertEqual(
            json.dumps(sheet(cases.chain())),
            json.dumps(sheet(json.loads(json.dumps(cases.chain())))),
        )

    def test_shipped_dossiers(self):
        found = library()
        self.assertEqual(len(found), 5)
        for name, item in found.items():
            with self.subTest(name):
                self.assertEqual(with_pins(item.document), item.document)
                validate(review(item), "v1/formal/review.schema.json")
                for row in item.evidence.values():
                    if row["record"]["checker"] == "oc.systems.quorum":
                        one, two = (b["value"].split(", ") for b in row["record"]["bounds"])
                        self.assertEqual(row["record"], enumerate_majorities(one, two))
        control = review(found["two-server-change-control"])
        self.assertEqual(control["exceptions"][0]["witness"]["items"], ["a, b", "c, d, e"])


class Assumptions(Base):
    def test_a_sound_chain_is_conditional(self):
        found = rows(cases.chain())
        self.expect(found["result"], "SUPPORTED")
        self.assertEqual(found["result"]["conditional_on"], ["reliable"])

    def test_a_changed_assumption_invalidates_what_rests_on_it(self):
        found = rows(cases.changed())
        for name in ("lemma", "result"):
            self.assertEqual(found[name]["state"], "INVALIDATED")
            self.assertEqual(found[name]["caused_by"], ["reliable"])
            self.assertIn("FORMAL_PREMISE_CHANGED", found[name]["reason_codes"])
        self.expect(found["unrelated"], "SUPPORTED")

    def test_a_withdrawn_assumption_does_too(self):
        found = rows(cases.chain(), ["reliable"])
        self.expect(found["result"], "INVALIDATED", "FORMAL_PREMISE_WITHDRAWN")
        self.expect(found["unrelated"], "SUPPORTED")
        self.assertReason("FORMAL_REFERENCE_UNKNOWN", sheet, cases.chain(), ["nobody"])

    def test_a_changed_domain_is_a_changed_premise(self):
        lemma = statement(
            "lemma", "CITED_THEOREM", citations=LINE_1, over=[("FORALL", "x", "three")]
        )
        result = statement("result", "CITED_THEOREM")
        document = dossier([lemma, result], steps=[step("result", "lemma")])
        document["domains"] = [
            d | {"size": 4} if d["domain_id"] == "three" else d for d in document["domains"]
        ]
        self.assertEqual(rows(document)["result"]["state"], "INVALIDATED")

    def test_new_evidence_changes_no_pin(self):
        document = cases.chain()
        document["statements"][2]["citations"] = LINE_1 * 2
        self.expect(rows(document)["result"], "SUPPORTED")

    def test_a_missing_premise_is_rejected(self):
        self.expect(
            self.one("CITED_THEOREM", citations=LINE_1, given=["absent"]),
            "REJECTED",
            "FORMAL_PREMISE_MISSING",
        )

    def test_a_conclusion_cannot_hide_an_assumption_of_its_inputs(self):
        document = cases.chain()
        document["statements"][3]["premises"] = []
        row = rows(document)["result"]
        self.expect(row, "REJECTED", "FORMAL_PREMISE_MISSING")
        self.assertEqual(row["caused_by"], ["reliable"])

    def test_explicitly_incompatible_assumptions_cannot_support_a_conclusion(self):
        on = assumption("on") | {"incompatible_with": ["off"]}
        off = assumption("off")
        one = statement("one", "CITED_THEOREM", citations=LINE_1, given=["on"])
        both = statement("both", "CITED_THEOREM", citations=LINE_1, given=["one", "off"])
        document = dossier([on, off, one, both])
        self.expect(rows(document)["one"], "SUPPORTED")
        result = rows(document)["both"]
        self.expect(result, "REJECTED", "FORMAL_ASSUMPTIONS_CONFLICT")
        self.assertEqual(result["caused_by"], ["off", "on"])
        self.assertEqual(rows(document, ["off"])["both"]["state"], "INVALIDATED")


class Steps(Base):
    def derive(self, before, after, standing="CITED_THEOREM", **changes):
        given = statement("a", "CITED_THEOREM", citations=LINE_1, over=before, predicate="p")
        target = statement("b", standing, over=after, predicate="p")
        return rows(dossier([given, target], steps=[step("b", "a", **changes)]))["b"]

    def test_valid_weakenings(self):
        every, some = ("FORALL", "x", "three"), ("EXISTS", "x", "three")
        for before, after in (
            ([every], [("FORALL", "x", "two")]),
            ([every], [some]),
            ([some], [("EXISTS", "x", "all")]),
            ([("EXISTS", "y", "all"), every], [every, ("EXISTS", "y", "all")]),
        ):
            with self.subTest(after=after):
                self.expect(self.derive(before, after), "SUPPORTED")

    def test_invalid_quantifier_changes(self):
        every, some = ("FORALL", "x", "three"), ("EXISTS", "x", "three")
        other = ("EXISTS", "y", "all")
        for before, after, code in (
            ([some], [every], "FORMAL_QUANTIFIER_CONFLICT"),
            ([some], [("EXISTS", "x", "two")], "FORMAL_QUANTIFIER_CONFLICT"),
            ([every, other], [other, every], "FORMAL_QUANTIFIER_CONFLICT"),
            ([every], [every, other], "FORMAL_QUANTIFIER_CONFLICT"),
            ([every], [("FORALL", "x", "all")], "FORMAL_DOMAIN_WIDENED"),
        ):
            with self.subTest(before=before, after=after):
                self.expect(self.derive(before, after), "REJECTED", code)

    def test_a_bad_step_counts_even_with_a_citation(self):
        given = statement(
            "a", "CITED_THEOREM", citations=LINE_1, over=[("EXISTS", "x", "all")], predicate="p"
        )
        target = given | {"statement_id": "b"}
        target["quantifiers"] = [{"kind": "FORALL", "symbol_id": "x", "domain_id": "all"}]
        found = rows(dossier([given, target], steps=[step("b", "a")]))
        self.expect(found["b"], "REJECTED", "FORMAL_QUANTIFIER_CONFLICT")

    def test_a_symbol_bound_twice(self):
        twice = [("FORALL", "x", "all"), ("EXISTS", "x", "all")]
        self.expect(
            self.one("CITED_THEOREM", citations=LINE_1, over=twice),
            "REJECTED",
            "FORMAL_QUANTIFIER_CONFLICT",
        )

    def test_a_step_without_support_stays_open(self):
        row = self.derive([], [], citations=[])
        self.expect(row, "OPEN", "FORMAL_STEP_UNSUPPORTED")
        self.assertEqual(row["supported_standing"], "UNKNOWN")

    def test_a_conclusion_is_no_stronger_than_its_weakest_input(self):
        bounded = statement(
            "a", "BOUNDED_OBSERVATION", over=[("FORALL", "x", "three")], evidence=["e"]
        )
        found = dossier(
            [bounded, statement("b", "CITED_THEOREM")],
            steps=[step("b", "a")],
            evidence=[evidence("e", record(), "three")],
        )
        self.expect(rows(found)["b"], "REJECTED", "FORMAL_BOUNDED_PROMOTION")

    def test_a_cycle_is_refused(self):
        pair = [statement("a", "CONJECTURE"), statement("b", "CONJECTURE")]
        looped = dossier(pair, steps=[step("a", "b"), step("b", "a")])
        self.assertReason("FORMAL_DEPENDENCY_CYCLE", Dossier, looped, SOURCES)
        self.assertReason(
            "FORMAL_DEPENDENCY_CYCLE",
            Dossier,
            dossier([statement("a", "CONJECTURE", given=["a"])]),
            SOURCES,
        )


class Evidence(Base):
    every = (("FORALL", "x", "three"),)

    def test_a_complete_run_supports_its_own_instance(self):
        row = self.one("CHECKED_INSTANCE", over=self.every, run=record(), covers=["three"])
        self.expect(row, "SUPPORTED")
        self.assertEqual(row["bounds"][0]["value"], "3")

    def test_a_finite_run_is_no_universal_claim(self):
        for over in ("all", "vague"):
            row = self.one(
                "CITED_THEOREM", over=[("FORALL", "x", over)], run=record(), covers=["three"]
            )
            self.assertEqual(row["state"], "REJECTED")
            self.assertIn("FORMAL_BOUNDED_PROMOTION", row["reason_codes"])
            self.assertEqual(row["supported_standing"], "BOUNDED_OBSERVATION")

    def test_bounded_proof_checks_do_not_support_universal_claims(self):
        result = rows(cases.bounded_proof())["claim"]
        self.expect(result, "REJECTED", "FORMAL_BOUNDED_PROMOTION")
        self.assertEqual(result["supported_standing"], "BOUNDED_OBSERVATION")
        finite = record(kind="PROOF_CHECK", exhaustive=True)
        accepted = self.one("CHECKED_INSTANCE", over=self.every, run=finite, covers=["three"])
        self.expect(accepted, "SUPPORTED")

    def test_an_unbounded_proof_record_requires_provenance_and_a_primary_citation(self):
        proof = record(kind="PROOF_CHECK", bounds=[], cases=None)
        good = self.one("CITED_THEOREM", run=proof)
        self.expect(good, "OPEN", "FORMAL_PROOF_CITATION_REQUIRED")
        unknown = proof["source"] | {"source_id": "unregistered"}
        mismatched = (
            proof["source"] | {"revision": "fixture:other"},
            proof["source"] | {"digest": "sha256:" + "0" * 64},
            proof["source"] | {"path": "different.txt"},
        )
        for origin in (None, unknown, *mismatched):
            with self.subTest(origin=origin):
                result = self.one("CITED_THEOREM", run=proof | {"source": origin})
                code = (
                    "FORMAL_RECORD_SOURCE_MISMATCH"
                    if origin in mismatched
                    else "FORMAL_SOURCE_MISSING"
                )
                self.assertEqual(result["state"], "REJECTED" if origin in mismatched else "OPEN")
                self.assertIn(code, result["reason_codes"])
                self.assertEqual(result["supported_standing"], "UNKNOWN")

    def test_a_citation_cannot_hide_a_contradictory_record(self):
        document = cases.conflicting_record()
        self.expect(rows(document)["claim"], "REJECTED", "FORMAL_RECORD_CONFLICT")
        report = sheet(document)
        self.assertEqual(report["exceptions"][0]["recorded_outcome"], "PASSED")
        self.assertEqual(report["exceptions"][0]["witness"]["items"], ["synthetic exception"])
        self.assertEqual(
            report["verification_records"][0]["registered_source"]["revision"], "fixture:formal-v1"
        )

    def test_step_and_obligation_bounds_are_reported_without_duplicates(self):
        target = statement("s", "CHECKED_INSTANCE", given=["a"], over=self.every)
        related = evidence("e", record(), "three")
        closed = obligation("s", state="DISCHARGED", evidence=["e"])
        document = dossier(
            [assumption("a"), target],
            steps=[step("s", "a", evidence=["e"], citations=[])],
            evidence=[related],
            obligations=[closed],
        )
        result = rows(document)["s"]
        self.expect(result, "SUPPORTED")
        self.assertEqual(result["bounds"], [{"evidence_id": "e", "name": "members", "value": "3"}])
        self.assertEqual(sheet(document)["verification_records"][0]["statements"], ["s"])

    def test_a_bare_claim_of_local_enumeration_is_checked_again(self):
        positive = enumerate_majorities("abc", "abcd")
        forged = positive | {"cases": positive["cases"] + 1}
        result = self.one("CHECKED_INSTANCE", over=self.every, run=forged, covers=["three"])
        self.expect(result, "REJECTED", "FORMAL_RECORD_CONFLICT")

    def test_an_incomplete_run_is_only_an_observation(self):
        for run, covers in (
            (record(exhaustive=False), ["three"]),
            (record(exhaustive=None), ["three"]),
            (record(), []),
        ):
            row = self.one("CHECKED_INSTANCE", over=self.every, run=run, covers=covers)
            self.expect(row, "REJECTED", "FORMAL_BOUNDED_PROMOTION")

    def test_runs_that_support_nothing(self):
        for changes, code in (
            ({"outcome": "TIMEOUT"}, "FORMAL_TIMEOUT_NOT_PROOF"),
            ({"outcome": "ERROR"}, "FORMAL_RUN_NOT_PASSED"),
            ({"outcome": "UNKNOWN"}, "FORMAL_RUN_NOT_PASSED"),
            ({"cases": 0}, "FORMAL_VACUOUS_RUN"),
        ):
            for standing in ("CHECKED_INSTANCE", "BOUNDED_OBSERVATION"):
                with self.subTest(code, standing=standing):
                    row = self.one(
                        standing, over=self.every, run=record(**changes), covers=["three"]
                    )
                    self.expect(row, "REJECTED", code)

    def test_unnamed_versions_bounds_and_properties_stay_open(self):
        for changes, code in (
            ({"checker_version": None}, "FORMAL_VERSION_UNKNOWN"),
            ({"bounds": []}, "FORMAL_BOUNDS_UNKNOWN"),
            ({"property": None}, "FORMAL_PROPERTY_UNKNOWN"),
        ):
            row = self.one("BOUNDED_OBSERVATION", over=self.every, run=record(**changes))
            self.expect(row, "OPEN", code)

    def test_an_exception_keeps_its_bounds(self):
        found = sheet(cases.membership())
        row = found["sheet"]["conjectures"][0]
        self.expect(row, "REJECTED", "FORMAL_EXCEPTION_WITNESSED")
        exception = found["exceptions"][0]
        self.assertEqual(exception["witness"]["size"], 5)
        self.assertEqual(exception["bounds"][1]["value"], "a, b, c, d, e")
        self.assertEqual(exception["statements"], ["two-more"])
        self.assertEqual(found["sheet"]["checked_instances"][0]["state"], "SUPPORTED")

    def test_a_vacuous_domain_is_rejected(self):
        row = self.one("CITED_THEOREM", citations=LINE_1, over=[("FORALL", "x", "none")])
        self.expect(row, "REJECTED", "FORMAL_VACUOUS_DOMAIN")

    def test_citations(self):
        self.expect(self.one("CITED_THEOREM"), "OPEN", "FORMAL_SOURCE_MISSING")
        self.expect(
            self.one("CITED_THEOREM", citations=LINE_2), "OPEN", "FORMAL_PRIMARY_NOT_RETRIEVED"
        )
        # A citation next to a run explains the run. It does not replace it.
        self.expect(
            self.one("CHECKED_INSTANCE", citations=LINE_1), "OPEN", "FORMAL_EVIDENCE_MISSING"
        )
        self.expect(self.one("STIPULATED"), "OPEN", "FORMAL_EVIDENCE_MISSING")

    def test_conjectures_and_unknowns_stay_open(self):
        for standing in ("CONJECTURE", "UNKNOWN"):
            self.expect(self.one(standing), "OPEN")
            row = self.one(standing, over=self.every, run=record(), covers=["three"])
            self.assertEqual((row["state"], row["supported_standing"]), ("OPEN", standing))


class Obligations(Base):
    def close(self, run, **changes):
        item = statement("s", "CONJECTURE", over=[("FORALL", "x", "three")])
        return sheet(
            dossier(
                [item],
                evidence=[evidence("e", run, "three")],
                obligations=[obligation("s", state="DISCHARGED", evidence=["e"], **changes)],
            )
        )["open_obligations"]

    def test_only_complete_evidence_closes_an_obligation(self):
        self.assertEqual(self.close(record()), [])
        for changes in ({"outcome": "TIMEOUT"}, {"exhaustive": False}, {"checker_version": None}):
            self.assertEqual(len(self.close(record(**changes))), 1)

    def test_an_open_obligation_keeps_its_statement_open(self):
        found = rows(
            dossier(
                [statement("s", "CITED_THEOREM", citations=LINE_1)], obligations=[obligation("s")]
            )
        )
        self.expect(found["s"], "OPEN", "FORMAL_OBLIGATION_OPEN")


class Contract(Base):
    def test_refused_dossiers(self):
        good = cases.chain()
        broken = statement("s", "CONJECTURE", evidence=["absent"])
        covers = [evidence("e", record(), "all")]
        for code, document in (
            ("UNSUPPORTED_VERSION", good | {"schema_version": "2.0"}),
            ("SCHEMA_INVALID", good | {"proved": True}),
            ("DUPLICATE_ID", dossier([assumption("a"), assumption("a")])),
            ("FORMAL_REFERENCE_UNKNOWN", dossier([broken])),
            ("FORMAL_DOMAIN_INVALID", dossier([assumption("a")], evidence=covers)),
            (
                "FORMAL_DOMAIN_INVALID",
                dossier([assumption("a")], domains=[cases.domain("d", "INFINITE", 3)], symbols=[]),
            ),
            (
                "FORMAL_DOMAIN_INVALID",
                dossier([assumption("a")], domains=[cases.domain("d", of="d")], symbols=[]),
            ),
        ):
            with self.subTest(code):
                self.assertReason(code, Dossier, document, SOURCES)


class Records(Base):
    def log(self, name):
        data = cases.logs()[name]
        found = read("tlc-log", data, SourceRef.from_dict(cases.source(data, "a.out")), name)
        validate(found, "v1/formal/record.schema.json")
        return found

    def test_logs(self):
        for name, outcome, exhaustive, count in (
            ("passed", "PASSED", True, 30),
            ("stopped", "UNKNOWN", False, 30),
            ("left-over", "UNKNOWN", False, 30),
            ("empty", "PASSED", True, 0),
            ("violated", "VIOLATED", False, 4),
            ("walked", "PASSED", False, 30),
            ("failed", "ERROR", False, None),
        ):
            with self.subTest(name):
                found = self.log(name)
                self.assertEqual(
                    (found["outcome"], found["exhaustive"], found["cases"]),
                    (outcome, exhaustive, count),
                )
        self.assertIn("FORMAL_VACUOUS_RUN", self.log("empty")["reason_codes"])
        self.assertIn("FORMAL_BOUNDS_UNKNOWN", self.log("passed")["reason_codes"])

    def test_a_violation_keeps_its_steps(self):
        found = self.log("violated")
        self.assertEqual(found["property"], "Agreement")
        self.assertEqual(found["witness"]["size"], 2)
        self.assertIsNone(found["witness"]["smallest"])

    def test_positional_action_and_temporal_violations_retain_exact_source_spans(self):
        for name in ("action-violation", "temporal-violation"):
            result = self.log(name)
            self.assertEqual(result["outcome"], "VIOLATED")
            witness = result["witness"]
            self.assertEqual(witness["size"], 2)
            loc = witness["locator"]
            original = line_span(cases.logs()[name], loc["start_line"], loc["end_line"])
            self.assertEqual(loc["span_digest"], digest_bytes(original))
            self.assertIn(b"/\\ x = 1", original)
            if name == "temporal-violation":
                self.assertEqual(witness["loop"], "Back to state 1: <Initial predicate>")
            else:
                self.assertEqual(
                    result["property"], "line 12, col 9 to line 12, col 30 of module M"
                )
        self.assertEqual(self.log("timeout")["outcome"], "TIMEOUT")

    def test_normalized_lean_report_names_the_output_and_artifact_revisions(self):
        folder = FIXTURE / "lean"
        args = (
            "formal", "record", "lean-report", str(folder),
            "--source", str(folder / "source.json"), "--case", "invented",
        )  # fmt: skip
        code, result = oc_testing.run_cli(*args)
        self.assertEqual(code, 0)
        self.assertEqual(result["kind"], "PROOF_CHECK")
        self.assertEqual(result["source"]["revision"], "fixture:formal-v1")
        self.assertEqual(result["artifact"]["digest"], digest_bytes(cases.PROOF_ARTIFACT))
        self.assertEqual((code, result), oc_testing.run_cli(*args))

    def test_a_person_can_fill_gaps_but_not_overwrite(self):
        bounds = [{"name": "members", "value": "3"}]
        filled = describe(self.log("passed"), "Agreement", bounds)
        self.assertEqual(filled["reason_codes"], [])
        self.assertReason("FORMAL_RECORD_CONFLICT", describe, filled, "Other", bounds)

    def test_manifest_and_quorum_result(self):
        manifest = {
            "modules": [
                {
                    "models": [
                        {"path": "m/A.cfg", "mode": "exhaustive search", "result": "success",
                         "distinctStates": 5},
                        {"path": "m/B.cfg", "mode": {"simulate": {"traceCount": 2}},
                         "result": "safety failure"},
                    ]
                }
            ]
        }  # fmt: skip
        result = {
            "experiment": "invented",
            "method": "exact_enumeration",
            "failure_domains": {"independent_acceptors": {"acceptors_per_domain": [1, 1, 1]}},
            "cross_phase_intersection": {
                "short": {"pairs": 9, "disjoint_pairs": 6, "phase1_size": 2, "phase2_size": 1}
            },
        }
        for adapter, document, case, outcome in (
            ("tla-manifest", manifest, "m/A.cfg", "PASSED"),
            ("tla-manifest", manifest, "m/B.cfg", "VIOLATED"),
            ("quorum-availability", result, "short", "VIOLATED"),
        ):
            data = json.dumps(document).encode()
            found = read(adapter, data, SourceRef.from_dict(cases.source(data, "r.json")), case)
            validate(found, "v1/formal/record.schema.json")
            self.assertEqual(found["outcome"], outcome)
            self.assertIn("FORMAL_VERSION_UNKNOWN", found["reason_codes"])
        result["cross_phase_intersection"]["short"]["disjoint_pairs"] = None
        data = json.dumps(result).encode()
        uncounted = SourceRef.from_dict(cases.source(data, "r.json"))
        self.assertReason(
            "FORMAL_RECORD_UNREADABLE", read, "quorum-availability", data, uncounted, "short"
        )

    def test_unreadable_or_changed_files(self):
        data = b"{}"
        source = SourceRef.from_dict(cases.source(data, "r.json"))
        for adapter in ("tlc-log", "tla-manifest", "quorum-availability"):
            self.assertReason("FORMAL_RECORD_UNREADABLE", read, adapter, data, source, "x")
        self.assertReason("DIGEST_MISMATCH", read, "tlc-log", b"[]", source, "x")

    def test_enumeration(self):
        self.assertEqual(enumerate_majorities("abc", "abcd")["outcome"], "PASSED")
        self.assertTrue(enumerate_majorities("abc", "abcde")["witness"]["smallest"])
        self.assertReason("FORMAL_VACUOUS_DOMAIN", enumerate_majorities, "", "a")
        self.assertReason("SYSTEMS_TOO_LARGE", enumerate_majorities, "abcdefghijklm", "a")


class Cli(Base):
    def test_a_dossier_file_with_its_own_sources(self):
        known = ("--evidence", str(FIXTURE / "evidence.json"))
        for name, code in (("chain", 0), ("changed-assumption", 3)):
            args = ("formal", "review", "--file", str(FIXTURE / f"{name}.json"))
            self.assertEqual(oc_testing.run_cli(*args, *known)[0], code)
            # Without its register the sources are unknown and nothing is reviewed.
            self.assertEqual(
                oc_testing.run_cli(*args)[1]["error"]["code"], "SYSTEMS_SOURCE_UNKNOWN"
            )

    def test_exit_codes(self):
        for args, code in (
            (("list",), 0),
            (("review", "casper-finality"), 4),
            (("review", "casper-finality", "--without", "two-thirds"), 3),
            (("review", "two-server-change-control"), 3),
            (("review", "absent"), 3),
            (("overlap", "a,b,c", "a,b,c,d"), 0),
        ):
            with self.subTest(args):
                self.assertEqual(oc_testing.run_cli("formal", *args)[0], code)

    def test_record(self):
        folder = FIXTURE / "logs"
        code, found = oc_testing.run_cli(
            "formal", "record", "tlc-log", str(folder),
            "--source", str(folder / "passed.source.json"), "--case", "passed",
        )  # fmt: skip
        self.assertEqual((code, found["checker_version"]), (0, "9.99 of 1 January 2000"))


class Probability(Base):
    def test_exact_voting_threshold_probability(self):
        for voters, threshold, chance, expected in (
            (3, 2, "1/2", (1, 2)),
            (2, 1, "1/3", (5, 9)),
            (4, 4, "1", (1, 1)),
            (4, 1, "0", (0, 1)),
            (64, 64, "1/3", (1, 3**64)),
        ):
            with self.subTest(chance=chance):
                args = ("formal", "probability", str(voters), str(threshold), "--chance", chance)
                code, report = oc_testing.run_cli(*args)
                self.assertEqual(code, 0)
                self.assertEqual((code, report), oc_testing.run_cli(*args))
                self.assertEqual(
                    report["probability"],
                    {"numerator": str(expected[0]), "denominator": str(expected[1])},
                )

    def test_probability_requires_a_bounded_electorate_and_rational_chance(self):
        for args in ((65, 1, "1/2"), (0, 1, "1/2"), (2, 3, "1/2"), (2, 1, "9/8"), (2, 1, "1/0")):
            self.assertReason("FORMAL_PROBABILITY_INPUT_INVALID", threshold_probability, *args)
