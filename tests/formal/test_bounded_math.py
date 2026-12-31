from __future__ import annotations

import copy
from fractions import Fraction
from itertools import product
from unittest.mock import patch

import oc_testing
from formal import cases
from formal import math_cases as sample
from oc.claims.graph import ClaimLog, new_graph
from oc.core.canonical import digest_bytes, load_file, pretty
from oc.core.cli import OK, REFUSED
from oc.core.contracts import SourceRef
from oc.core.schema import validate
from oc.formal.claims import dossier_export
from oc.formal.dossier import Dossier, with_pins
from oc.formal.expressions import Context, evaluate_case
from oc.formal.probability import threshold_probability, vote_model
from oc.formal.records import read
from oc.formal.review import review
from oc.formal.temporal import check_temporal
from oc.review.ledger import ReviewLedger
from oc.rights.policy import RightsPolicy
from oc.systems.evidence import Register
from oc.systems.graph import extend
from rights import website

FIXTURE = oc_testing.FIXTURES / "formal" / "math"


def findings(document, register=None):
    result = review(Dossier(document, register or Register(cases.register())))
    validate(result, "v1/formal/review.schema.json")
    return {row["statement_id"]: row for group in result["sheet"].values() for row in group}


class ExactCases(oc_testing.Case):
    def test_exact_answer_benchmark_and_replay(self):
        for case in load_file(FIXTURE / "exercises.json")["cases"]:
            with self.subTest(case=case["case_id"]):
                action, name = case["command"]
                args = ("formal", action, str(FIXTURE / name))
                code, found = oc_testing.run_cli(*args)
                self.assertEqual(found[case["field"]], case["expected"])
                expected = (
                    REFUSED if found["status"] in {"COUNTEREXAMPLE", "VIOLATED_IN_MODEL"} else OK
                )
                self.assertEqual(code, expected)
                self.assertEqual((code, found), oc_testing.run_cli(*args))

    def test_rational_ring_normalization_properties(self):
        for a, b, d in product((-3, 0, 1, 4), repeat=3):
            with self.subTest(a=a, b=b, d=d):
                scale = abs(d) + 1
                first = sample.ratio(f"{a}/{scale}")
                second = sample.ratio(f"{b}/2")
                one = evaluate_case(sample.mathematical(sample.expr("add", first, second)))
                other = evaluate_case(sample.mathematical(sample.expr("add", second, first)))
                self.assertEqual(one["value"], str(Fraction(2 * a + b * scale, 2 * scale)))
                self.assertEqual(one["expression_digest"], other["expression_digest"])
        doubled = sample.mathematical(sample.ratio("-10/6"))
        reduced = sample.mathematical(sample.ratio("-5/3"))
        self.assertEqual(
            evaluate_case(doubled)["expression_digest"], evaluate_case(reduced)["expression_digest"]
        )

    def test_vote_distribution_matches_homogeneous_binomial_and_total_mass(self):
        for voters in range(1, 7):
            for threshold in range(1, voters + 1):
                for chance in ("0", "1/3", "1"):
                    case = sample.independent_vote() | {
                        "chances": [chance] * voters,
                        "threshold": threshold,
                    }
                    report = vote_model(case)
                    legacy = threshold_probability(voters, threshold, chance)["probability"]
                    self.assertEqual(
                        Fraction(report["probability"]),
                        Fraction(int(legacy["numerator"]), int(legacy["denominator"])),
                    )
                    self.assertEqual(
                        sum(map(Fraction, report["affirmative_count_distribution"])), 1
                    )
        self.assertReason(
            "FORMAL_PROBABILITY_INPUT_INVALID",
            vote_model,
            sample.independent_vote() | {"threshold": 4},
        )

    def test_alpha_equivalence_and_quantifier_order(self):
        before = sample.ordered_quantifiers(False)
        rename = sample.mathematical(
            sample.q(
                "forall",
                "p",
                "people",
                sample.q(
                    "exists",
                    "q",
                    "people",
                    sample.expr("edge", sample.var("p"), sample.var("q"), graph="members"),
                ),
            )
        )
        left = evaluate_case(before)
        self.assertEqual(left["normal_form"], evaluate_case(rename)["normal_form"])
        self.assertNotEqual(
            left["expression_digest"],
            evaluate_case(sample.ordered_quantifiers(True))["expression_digest"],
        )
        shuffled = copy.deepcopy(before)
        shuffled["context"]["domains"].reverse()
        shuffled["context"]["graphs"][0]["edges"].reverse()
        self.assertEqual(left["context_digest"], evaluate_case(shuffled)["context_digest"])

    def test_unknown_and_malformed_terms(self):
        context = Context(sample.CTX)
        for value in (
            sample.var("never-bound"),
            sample.expr("member", sample.num(1), sample.expr("set", value=["a"])),
            sample.expr("add", sample.num(1), sample.ratio("1/1")),
            sample.expr("size", sample.num(0)),
        ):
            self.assertReason("FORMAL_EXPRESSION_INVALID", context.term, value)
        empty = copy.deepcopy(sample.CTX)
        empty["domains"][0]["members"] = []
        self.assertReason(
            "FORMAL_VACUOUS_DOMAIN",
            evaluate_case,
            sample.ordered_quantifiers(False) | {"context": empty},
        )
        bad = sample.ratio("1/0")
        self.assertReason("FORMAL_EXPRESSION_UNDEFINED", context.term, bad)

    def test_partial_and_resource_limits_abstain(self):
        no = sample.expr("boolean", value=False)
        cases_to_check = (
            (sample.mathematical(sample.num(1), assumptions=[no]), "FORMAL_ASSUMPTIONS_CONFLICT"),
            (
                sample.mathematical(sample.expr("div", sample.ratio("1"), sample.ratio("0"))),
                "FORMAL_EXPRESSION_UNDEFINED",
            ),
            (sample.exact_fraction() | {"max_operations": 1}, "FORMAL_COMPUTATION_LIMIT"),
            (
                sample.mathematical(sample.expr("mul", *[sample.num(10**45)] * 30)),
                "FORMAL_COMPUTATION_LIMIT",
            ),
        )
        for case, reason in cases_to_check:
            with self.subTest(reason=reason):
                result = evaluate_case(case)
                self.assertEqual((result["status"], result["reason"]), ("NO_DECISION", reason))
                self.assertIsNone(result["value"])

    def test_finite_quorum_result_keeps_its_bindings(self):
        result = evaluate_case(sample.quorum_counterexample())
        bindings = result["bindings"]
        self.assertEqual([x["domain"] for x in bindings], ["first-quorums", "second-quorums"])
        first, second = [set(x["value"]) for x in bindings]
        self.assertFalse(first & second)
        self.assertEqual((len(first), len(second)), (2, 2))
        self.assertEqual(result["scope"]["domain_sizes"]["first-quorums"], 3)


class TemporalCases(oc_testing.Case):
    def test_eventuality_against_independent_bounded_walk_enumeration(self):
        names = ["a", "b"]
        candidates = list(product(names, repeat=2))
        for mask in range(16):
            edges = [list(pair) for i, pair in enumerate(candidates) if mask & (1 << i)]
            successors = {a: [b for left, b in edges if left == a] or [a] for a in names}
            for marked in ([], ["a"], ["b"], ["a", "b"]):
                with self.subTest(mask=mask, marked=marked):
                    # An avoiding walk of n edges repeats a vertex and can stay there forever.
                    after = set() if "a" in marked else {"a"}
                    for _ in names:
                        after = {
                            end for start in after for end in successors[start] if end not in marked
                        }
                    found = check_temporal(
                        sample.transition(
                            "INEVITABLY",
                            states=names,
                            edges=edges,
                            initial=["a"],
                            holds_at=marked,
                        )
                    )
                    self.assertEqual(
                        found["status"], "VIOLATED_IN_MODEL" if after else "HOLDS_IN_MODEL"
                    )
                    if after:
                        witness = found["counterexample"]
                        path = witness["states"]
                        self.assertEqual(path[witness["loop_from"]], path[-1])
                        self.assertFalse(set(path) & set(marked))
                        self.assertTrue(
                            all(b in successors[a] for a, b in zip(path, path[1:], strict=False))
                        )

    def test_reachable_and_inevitable_are_distinct(self):
        got = check_temporal(sample.transition("INEVITABLY"))
        self.assertEqual(got["counterexample"]["states"], ["idle", "wait", "retry", "wait"])
        self.assertEqual(got["scope"]["fairness"], "NONE")
        self.assertEqual(check_temporal(sample.transition("REACHABLE"))["status"], "HOLDS_IN_MODEL")

    def test_invariant_returns_a_shortest_prefix(self):
        got = check_temporal(sample.transition("INVARIANT", holds_at=["idle", "wait", "ready"]))
        self.assertEqual(got["counterexample"]["states"], ["idle", "wait", "retry"])
        self.assertIsNone(got["counterexample"]["loop_from"])
        case = sample.transition("INVARIANT", holds_at=["idle", "wait", "ready", "retry"])
        self.assertEqual(check_temporal(case)["status"], "HOLDS_IN_MODEL")

    def test_deadlock_is_a_totalized_stuttering_state(self):
        case = sample.transition(
            "INEVITABLY", states=["start", "goal"], edges=[], initial=["start"], holds_at=["goal"]
        )
        got = check_temporal(case)
        self.assertEqual(got["counterexample"]["states"], ["start", "start"])
        self.assertEqual(got["counterexample"]["loop_from"], 0)
        self.assertEqual(got["stuttering_added"], ["goal", "start"])
        self.assertReason(
            "FORMAL_REFERENCE_UNKNOWN", check_temporal, case | {"holds_at": ["unknown"]}
        )


class FormalDependencies(oc_testing.Case):
    def test_graph_scope_tracks_context_and_expression(self):
        document = sample.typed_dossier()
        register = Register(cases.register())
        before = Dossier(document, register)
        at, later, until = "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z", "2027-01-01T00:00:00Z"
        graph, _ = extend(new_graph(), dossier_export(before), at, until)
        claim = next(iter(ClaimLog(graph).claims(at)))
        scope = findings(document)["result"]["typed_scope"]
        self.assertEqual(
            claim.body["population_id"], f"formal.context.{scope['context_digest'][7:]}"
        )
        self.assertIn(scope["expression_digest"], claim.body["qualifier"])

        modified = copy.deepcopy(document)
        modified["math_context"]["domains"][0]["members"].append("different")
        after = Dossier(with_pins(modified), register)
        result, report = extend(graph, dossier_export(after), later, until)
        updated = next(iter(ClaimLog(result).claims(later)))
        self.assertEqual(report["revised"], [updated.body["claim_id"]])
        self.assertNotEqual(updated.body["population_id"], claim.body["population_id"])
        self.assertEqual(updated.body["previous_revision"], claim.digest)

    def test_checked_logical_rule_and_fabricated_inference_with_citation(self):
        valid = findings(sample.typed_dossier())
        self.assertEqual(valid["result"]["supported_standing"], "CHECKED_INSTANCE")
        self.assertEqual(valid["result"]["typed_scope"]["inferences"][0]["rule"], "MODUS_PONENS")
        case = sample.typed_dossier(True)
        case["statements"][-1].update(standing="CITED_THEOREM", citations=cases.LINE_1)
        invalid = findings(case)
        self.assertEqual(invalid["result"]["state"], "REJECTED")
        self.assertIn("FORMAL_INFERENCE_INVALID", invalid["result"]["reason_codes"])

    def test_syntactic_conflict_uses_transitive_assumptions(self):
        document = sample.typed_dossier()
        a = document["statements"][0]["expression"]
        document["statements"].append(
            cases.assumption("opposite") | {"expression": sample.expr("not", a)}
        )
        document["statements"][-2]["premises"] += cases.uses("opposite")
        row = findings(with_pins(document))["result"]
        self.assertIn("FORMAL_ASSUMPTIONS_CONFLICT", row["reason_codes"])
        self.assertEqual(row["caused_by"], ["given", "opposite"])

    def test_changed_ancestor_of_a_quantified_domain_invalidates_its_dependents(self):
        before = cases.dossier(
            [
                cases.statement(
                    "base", "STIPULATED", role="ASSUMPTION", over=[("FORALL", "x", "two")]
                ),
                cases.statement("result", "CITED_THEOREM", given=["base"], citations=cases.LINE_1),
            ]
        )
        self.assertEqual(findings(before)["result"]["state"], "SUPPORTED")
        parent = next(domain for domain in before["domains"] if domain["domain_id"] == "three")
        parent["size"] = 4
        after = findings(before)
        self.assertEqual(after["result"]["state"], "INVALIDATED")
        self.assertIn("FORMAL_PREMISE_CHANGED", after["result"]["reason_codes"])

    def test_changed_typed_context_and_withdrawal_invalidate_premises(self):
        document = copy.deepcopy(sample.typed_dossier())
        document["math_context"]["domains"][0]["members"].append("different")
        self.assertEqual(findings(document)["result"]["state"], "INVALIDATED")
        evidence = Register(cases.register())
        sheet = review(Dossier(sample.typed_dossier(), evidence), ["given"])
        self.assertEqual(sheet["sheet"]["checked_instances"][0]["state"], "INVALIDATED")


class Captures(oc_testing.Case):
    def test_concat_run_and_quoted_success_are_refused_or_unknown(self):
        passed = cases.logs()["passed"]
        partial = (
            b"TLC2 Version invented\n"
            b"120 states generated, 53 distinct states found, 0 states left on queue.\n"
        )
        both = passed + partial
        self.assertReason(
            "FORMAL_RECORD_UNREADABLE",
            read,
            "tlc-log",
            both,
            SourceRef.from_dict(cases.source(both, "both.out")),
            "both",
        )
        fake = passed.replace(
            b"Model checking completed.", b"A comment quoted Model checking completed."
        )
        receipt = read(
            "tlc-log", fake, SourceRef.from_dict(cases.source(fake, "quoted.out")), "quoted"
        )
        self.assertEqual(receipt["outcome"], "UNKNOWN")

    def test_scoped_lean_capture_links_exact_claim_and_coverage(self):
        target, capture, _artifact = sample.capture("lean-report")
        raw = pretty(capture).encode()
        source = cases.source(raw, "capture.json")
        found = read("lean-report", raw, SourceRef.from_dict(source), "scoped-lean")
        evidence = cases.register()
        for item, name in [
            (source, "Invented captured result"),
            (capture["artifact"], "Invented artifact"),
        ]:
            evidence["sources"].append(
                {"source": item, "title": name, "edition": "1", "role": "EVIDENCE"}
            )
        target["evidence"] = [cases.evidence("capture", found, "three")]
        target["statements"][0]["evidence"] = ["capture"]
        self.assertEqual(
            findings(target, Register(evidence))["candidate"]["supported_standing"],
            "CHECKED_INSTANCE",
        )
        for field, value in (("text", "Changed scope"), ("predicate", "changed")):
            altered = copy.deepcopy(target)
            altered["statements"][0][field] = value
            row = findings(altered, Register(evidence))["candidate"]
            self.assertIn("FORMAL_RECORD_SCOPE_MISMATCH", row["reason_codes"])
        altered = copy.deepcopy(target)
        altered["evidence"][0]["covers"] = ["two"]
        self.assertIn(
            "FORMAL_RECORD_SCOPE_MISMATCH",
            findings(altered, Register(evidence))["candidate"]["reason_codes"],
        )

    def test_tlc_normalized_capture_keeps_lasso_and_rejects_bad_binding(self):
        data = load_file(FIXTURE / "tlc-report" / "capture.json")
        content = pretty(data).encode()
        result = read(
            "tlc-report", content, SourceRef.from_dict(cases.source(content, "capture.json")), "run"
        )
        self.assertEqual(result["witness"]["states"], ["idle", "wait", "retry"])
        self.assertEqual(result["witness"]["loop_from"], 1)
        for change in (
            {"bounds": [{"name": "members", "value": "5"}]},
            {"witness": data["witness"] | {"loop_from": 4}},
            {"scope": data["scope"] | {"mode": "SIMULATION"}, "exhaustive": True},
        ):
            with self.subTest(change=change):
                raw = pretty(data | change).encode()
                self.assertReason(
                    "FORMAL_RECORD_SCOPE_MISMATCH",
                    read,
                    "tlc-report",
                    raw,
                    SourceRef.from_dict(cases.source(raw, "capture.json")),
                    "run",
                )

    def test_cli_rights_check_precedes_read(self):
        path = self.tempdir()
        local = FIXTURE / "tlc-report"
        policy_doc = website.policy()
        policy_doc["scopes"] = [
            {
                "repository": "onConsensus/synthetic",
                "revisions": ["fixture:formal-v1"],
                "min_sensitivity": "public",
                "rules": [website.rule("capture", ["capture.json"], "mit")],
                "spans": [],
            }
        ]
        ledger = website.confirmations(policy_doc)
        policy = RightsPolicy(policy_doc, ReviewLedger(ledger.document))
        oc_testing.write_tree(
            path,
            {
                "policy.json": pretty(policy_doc).encode(),
                "reviews.json": pretty(ledger.document).encode(),
            },
        )
        args = (
            "formal",
            "record",
            "tlc-report",
            str(local),
            "--source",
            str(local / "source.json"),
            "--case",
            "invented",
            "--policy",
            str(path / "policy.json"),
            "--policy-revision",
            policy.revision,
            "--as-of",
            website.AS_OF,
            "--audience",
            "operator",
        )
        with patch("oc.formal.commands.read_below") as reader:
            _, outcome = oc_testing.run_cli(*args)
            self.assertEqual(outcome["error"]["code"], "RIGHTS_UNKNOWN")
            reader.assert_not_called()
        code, result = oc_testing.run_cli(*args, "--reviews", str(path / "reviews.json"))
        self.assertEqual(code, OK)
        self.assertEqual(result["outcome"], "VIOLATED")

    def test_changed_capture_is_refused_before_parsing(self):
        raw = b"changed"
        source = SourceRef.from_dict(cases.source(b"original", "capture.json"))
        self.assertNotEqual(digest_bytes(raw), source.digest)
        self.assertReason("DIGEST_MISMATCH", read, "tlc-report", raw, source, "run")
