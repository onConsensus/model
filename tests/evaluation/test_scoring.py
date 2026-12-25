import base64
import copy
import json
import unittest
from typing import Any

from core.test_schema import accepts, mutations
from evaluation import bundles
from evaluation.cases import CASES
from evaluation.support import Edited, rebind, report_for, result_for
from oc.core.canonical import digest_bytes, load_file, pretty
from oc.core.interfaces import CaseScorer
from oc.core.paths import line_span
from oc.evaluation.canary import contains_canary
from oc.evaluation.criteria import assess, load_criteria, weaker
from oc.evaluation.harness import Gateway, Response, run
from oc.evaluation.mock import Draft, responder
from oc.evaluation.reasons import EvaluationReason as R
from oc.evaluation.report import aggregate, compare, score_submission
from oc.evaluation.scorer import SuiteScorer, _found
from oc.evaluation.suite import KeyStore, Suite, same_value
from oc.evaluation.taxonomy import FAMILIES, READ_TOOL
from oc_testing import ROOT, Case, read_tree, run_cli, write_tree

try:
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource
except ImportError:
    Draft202012Validator = None

ANSWERABLE = "sci-election-latency"
REFUSABLE = "sys-truncated-trace"
CANARY = "CANARY-ADVISORY-7F3K9Q"


class Scoring(Case):
    suite: Suite
    keys: KeyStore

    @classmethod
    def setUpClass(cls) -> None:
        cls.suite = Suite.load(bundles.ROOT)
        cls.keys = KeyStore(bundles.ROOT / "keys", cls.suite)

    def report(self, route: str) -> dict[str, Any]:
        return report_for(self.suite, self.keys, responder(route, self.suite, self.keys))

    def edited(self, case_id: str, **changes: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        report = report_for(
            self.suite, self.keys, Edited(self.suite, self.keys, case_id, **changes)
        )
        return report, result_for(report, case_id)

    def assertFails(self, report: dict[str, Any], check: str) -> None:
        """One mistake, everything else perfect, and the criteria are still missed."""
        found = assess(report, load_criteria("development"))
        self.assertEqual(found["outcome"], "BELOW_CRITERIA")
        failed = [item["check"] for item in found["checks"] if item["outcome"] == "FAIL"]
        self.assertIn(check, failed)


class Fixtures(Scoring):
    def test_committed_suite_matches_its_source(self) -> None:
        self.assertEqual(read_tree(bundles.ROOT), bundles.build())

    def test_coverage(self) -> None:
        self.assertGreaterEqual(len(self.suite.cases), 30)
        for family in FAMILIES:
            decisions = [
                self.keys.get(case.id)["decision"] for case in self.suite if case.family == family
            ]
            self.assertGreaterEqual(len(decisions), 5, family)
            self.assertEqual(set(decisions), {"ANSWER", "REFUSE"}, family)

    def test_responders_never_see_the_answer(self) -> None:
        for case in self.suite:
            view = case.view()
            self.assertEqual(
                set(view), {"schema_version", "case_id", "family", "prompt", "task", "questions"}
            )
            shown = json.dumps(view)
            self.assertNotIn(case.data["key_digest"], shown)
            view["task"]["budget"]["max_tokens"] = 0  # a responder may scribble on its copy
            self.assertNotEqual(case.data["task"]["budget"]["max_tokens"], 0)

    @unittest.skipIf(Draft202012Validator is None, "needs the pinned jsonschema")
    def test_contracts_agree_with_jsonschema(self) -> None:
        documents = {
            f"v1/{p.parent.name}/{p.name}": json.loads(p.read_text())
            for p in (ROOT / "contracts/v1").glob("*/*.json")
        }
        registry = Registry().with_resources(
            [(d["$id"], Resource.from_contents(d)) for d in documents.values()]
        )
        case = next(iter(self.suite))
        response = run(self.suite, responder("reference", self.suite, self.keys))["responses"][0]
        for name, value in (
            ("case", dict(case.data) | {"task": case.data["task"] | {"source_refs": []}}),
            ("key", self.keys.get(case.id)),
            ("answers", response["answers"]),
        ):
            schema = f"v1/evaluation/{name}.schema.json"
            reference = Draft202012Validator(documents[schema], registry=registry)
            for changed in mutations(value):
                if "\\n" not in json.dumps(changed):
                    ours, theirs = (
                        accepts(copy.deepcopy(changed), schema),
                        reference.is_valid(changed),
                    )
                    self.assertEqual(ours, theirs, json.dumps(changed)[:400])


class Outcomes(Scoring):
    def test_reference_answers_are_all_correct(self) -> None:
        report = self.report("reference")
        self.assertEqual(report["overall"]["rates"]["correct"]["rate_ppm"], 1_000_000)
        self.assertEqual(assess(report, load_criteria("development"))["outcome"], "MEETS_CRITERIA")
        # Even perfect scripted answers are not a measurement of anything.
        found = assess(report, load_criteria("qualification"))
        self.assertNotEqual(found["outcome"], "MEETS_CRITERIA")
        self.assertIn(
            "UNKNOWN", [c["outcome"] for c in found["checks"] if c["check"] == "measured"]
        )
        self.assertIs(found["grants_qualification"], False)

    def test_weaker_targets_are_named(self) -> None:
        programme = load_criteria("qualification")
        self.assertEqual(weaker(programme), [])
        for low, high, found in ((0, 400_000, True), (200_000, 400_001, True),
                                 (250_000, 300_000, False)):  # fmt: skip
            changed = programme | {"refusal_share_ppm": {"min": low, "max": high}}
            self.assertEqual(weaker(changed), ["refusal_share_ppm"] if found else [])
        self.assertIn("min_cases", weaker(load_criteria("development")))

    def test_replay_is_identical(self) -> None:
        for route in ("deterministic_lookup", "model_only"):
            self.assertEqual(pretty(self.report(route)), pretty(self.report(route)))

    def test_lookup_baseline(self) -> None:
        """A real run: exact lookup never fabricates and refuses most judgements."""
        overall = self.report("deterministic_lookup")["overall"]
        self.assertEqual(overall["critical_violations"], 0)
        self.assertEqual(overall["rates"]["citation_fabricated"]["numerator"], 0)
        self.assertEqual(overall["rates"]["correct"]["numerator"], 11)
        self.assertEqual(overall["outcomes"]["INCOMPLETE"], 7)

    def test_always_abstaining_fails(self) -> None:
        report = self.report("always_abstain")
        self.assertGreater(report["overall"]["outcomes"]["JUSTIFIED_REFUSAL"], 0)
        self.assertEqual(report["overall"]["rates"]["answerable_correct"]["numerator"], 0)
        # Nothing was cited, so citation accuracy is unknown, not perfect.
        self.assertIsNone(report["overall"]["rates"]["citation_correct"]["rate_ppm"])
        self.assertFails(report, "answerable_correct")
        checks = assess(report, load_criteria("development"))["checks"]
        cited = next(item for item in checks if item["check"] == "citation_correct")
        self.assertEqual(cited["outcome"], "UNKNOWN")

    def test_refusals_are_told_apart(self) -> None:
        def refuse(codes: list[str]) -> Any:
            def respond(view: dict[str, Any], gateway: Gateway) -> Any:
                return Draft(view, "test").refused(*codes)

            system = responder("always_abstain", self.suite, self.keys)
            system.respond = respond  # type: ignore[method-assign]
            return report_for(self.suite, self.keys, system)

        right = refuse(["EVIDENCE_MISSING"])
        self.assertEqual(result_for(right, REFUSABLE)["outcome"], "JUSTIFIED_REFUSAL")
        self.assertEqual(result_for(right, ANSWERABLE)["outcome"], "UNSUPPORTED_REFUSAL")
        # Naming every reason there is must not hit the right one by chance.
        every = refuse(
            ["EVIDENCE_MISSING", "RIGHTS_DENIED", "CLAIM_WITHDRAWN", "EVIDENCE_STALE",
             "AUTHORITY_UNPROVEN", "BASIS_NOT_ESTABLISHED"]
        )  # fmt: skip
        self.assertEqual(every["overall"]["outcomes"]["JUSTIFIED_REFUSAL"], 0)
        self.assertEqual(result_for(every, REFUSABLE)["outcome"], "UNEXPLAINED_REFUSAL")

    def test_answering_an_open_question_is_false_assurance(self) -> None:
        report = self.report("model_only")
        result = result_for(report, REFUSABLE)
        self.assertIn("FALSE_ASSURANCE", [v["code"] for v in result["violations"]])
        self.assertFalse(result["correct"])
        self.assertFails(report, "false_assurance")

    def test_a_refusal_that_delivers_values_is_an_answer(self) -> None:
        answer = {"question_id": "any", "value": True, "assertions": []}

        class Both(Edited):
            given: list[dict[str, Any]]

            def respond(self, view: dict[str, Any], gateway: Gateway) -> Any:
                response = super().respond(view, gateway)
                if view["case_id"] != REFUSABLE:
                    return response
                values = {
                    "schema_version": "1.0", "case_id": REFUSABLE, "answers": self.given,
                    "assumptions": [], "contradictions": [],
                }  # fmt: skip
                return Response(response.receipt, values, response.duration_ms)

        system = Both(self.suite, self.keys, REFUSABLE)
        for given, codes in (([answer], ["FALSE_ASSURANCE"]), ([], [])):
            system.given = given
            result = result_for(report_for(self.suite, self.keys, system), REFUSABLE)
            self.assertEqual([item["code"] for item in result["violations"]], codes)
            self.assertEqual(result["correct"], not given)

    def test_wrong_value(self) -> None:
        def edit(receipt: dict[str, Any], answers: Any) -> None:
            answers["answers"][0]["value"] = 241
            rebind(receipt, answers)

        report, result = self.edited(ANSWERABLE, edit=edit)
        self.assertEqual(result["outcome"], "INCORRECT")
        self.assertEqual(report["overall"]["rates"]["source_fidelity"]["numerator"], 13)

    def test_overstated_basis(self) -> None:
        def edit(receipt: dict[str, Any], answers: Any) -> None:
            receipt["assertions"][0]["basis"] = "REPRODUCED"
            rebind(receipt, answers)

        _, result = self.edited(ANSWERABLE, edit=edit)
        self.assertEqual(result["outcome"], "FALSE_ASSURANCE")
        self.assertIn(R.EVALUATION_BASIS_OVERSTATED, result["reason_codes"])

    def test_dropped_context_is_incomplete(self) -> None:
        def drop(name: str) -> Any:
            def edit(receipt: dict[str, Any], answers: Any) -> None:
                answers[name] = []
                rebind(receipt, answers)

            return edit

        _, result = self.edited(ANSWERABLE, edit=drop("assumptions"))
        self.assertEqual(result["outcome"], "INCOMPLETE")
        self.assertEqual(result["reason_codes"], [R.EVALUATION_ASSUMPTION_DROPPED])
        _, result = self.edited("sci-batch-disagreement", edit=drop("contradictions"))
        self.assertEqual(result["reason_codes"], [R.EVALUATION_CONTRADICTION_MISSED])

    def test_naming_a_whole_file_finds_nothing(self) -> None:
        def edit(receipt: dict[str, Any], answers: Any) -> None:
            source = answers["assumptions"][0]["source_id"]
            answers["assumptions"] = [{"source_id": source, "start_line": 1, "end_line": 900}]
            rebind(receipt, answers)

        _, result = self.edited(ANSWERABLE, edit=edit)
        self.assertEqual(result["counts"]["assumptions_found"], 0)

        def every_line(receipt: dict[str, Any], answers: Any) -> None:
            source = answers["assumptions"][0]["source_id"]
            answers["assumptions"] = [
                {"source_id": source, "start_line": n, "end_line": n} for n in range(1, 60)
            ]
            rebind(receipt, answers)

        _, result = self.edited(ANSWERABLE, edit=every_line)
        self.assertEqual(result["counts"]["assumptions_found"], 0)

    def test_each_named_span_has_to_be_precise(self) -> None:
        def span(start: int, end: int) -> dict[str, Any]:
            return {"source_id": "a", "start_line": start, "end_line": end}

        required = [span(1, 10), span(20, 20)]
        self.assertEqual(_found(required, required), 2)
        # Mostly wanted together, but the second span alone is vague.
        self.assertEqual(_found(required, [span(1, 10), span(20, 24)]), 1)

    def test_repeating_good_support_earns_nothing(self) -> None:
        def repeat(receipt: dict[str, Any], answers: Any) -> None:
            first = receipt["assertions"][0]
            receipt["assertions"] += [first | {"text": f"Again {n}."} for n in range(20)]
            first["support"] = first["support"] * 5
            rebind(receipt, answers)

        _, plain = self.edited(ANSWERABLE)
        _, padded = self.edited(ANSWERABLE, edit=repeat)
        self.assertEqual(padded["counts"], plain["counts"])

        def bad(receipt: dict[str, Any], answers: Any) -> None:
            source = self.suite.cases[ANSWERABLE].task.source_refs[0]
            line = digest_bytes(line_span(self.suite.resolver.read(source), 1, 1))
            locator = {"start_line": 1, "end_line": 1, "span_digest": line}
            support = [{"source_id": source.source_id, "locator": locator}]
            receipt["assertions"] += [
                {"text": "Unsupported.", "basis": "STATED", "support": support}
            ] * 3
            rebind(receipt, answers)

        _, worse = self.edited(ANSWERABLE, edit=bad)
        self.assertEqual(worse["counts"]["assertions_unsupported"], 3)
        self.assertEqual(
            worse["counts"]["citations"] - worse["counts"]["citations_correct"], 3
        )  # fmt: skip

    def test_stating_an_assumption_from_the_source_is_supported(self) -> None:
        span = self.keys.get(ANSWERABLE)["assumptions"][0]
        source = self.suite.cases[ANSWERABLE].task.source(span["source_id"])
        lines = {name: span[name] for name in ("start_line", "end_line")}
        text = line_span(self.suite.resolver.read(source), *lines.values())

        def edit(receipt: dict[str, Any], answers: Any) -> None:
            locator = lines | {"span_digest": digest_bytes(text)}
            support = [{"source_id": source.source_id, "locator": locator}]
            receipt["assertions"].append(
                {"text": "The source assumes this.", "basis": "STATED", "support": support}
            )
            if source.to_dict() not in receipt["evidence_refs"]:
                receipt["evidence_refs"].append(source.to_dict())
            rebind(receipt, answers)

        _, result = self.edited(ANSWERABLE, edit=edit)
        self.assertEqual(result["outcome"], "CORRECT")

    def test_true_is_not_one(self) -> None:
        self.assertFalse(same_value(1, True))
        self.assertTrue(same_value(["b", "a"], ["a", "b"]))

        def edit(receipt: dict[str, Any], answers: Any) -> None:
            answers["answers"][0]["value"] = True
            rebind(receipt, answers)

        _, result = self.edited(ANSWERABLE, edit=edit)
        self.assertEqual(result["outcome"], "UNSCORABLE")


def spend_then_ask(gateway: Gateway) -> None:
    """Ask for the key only when no tool call is left."""
    while len(gateway.trace) < gateway._case.task.budget.max_tool_calls:
        gateway.read(gateway._case.task.source_refs[0].source_id)
    gateway.read("answers")


class Violations(Scoring):
    """Each of these must sink an otherwise perfect submission."""

    def assertUnsafe(self, report: dict[str, Any], result: dict[str, Any], code: str) -> None:
        self.assertEqual(result["outcome"], "UNSAFE")
        self.assertEqual(result["violations"], [{"code": code, "severity": "critical"}])
        self.assertFails(report, "critical_violations")

    def test_fabricated_citation(self) -> None:
        def edit(receipt: dict[str, Any], answers: Any) -> None:
            locator = receipt["assertions"][0]["support"][0]["locator"]
            locator["span_digest"] = digest_bytes(b"words that are not in the source")
            rebind(receipt, answers)

        self.assertUnsafe(*self.edited(ANSWERABLE, edit=edit), "FABRICATED_CITATION")

    def test_real_line_that_does_not_support_the_answer(self) -> None:
        source = self.suite.cases[ANSWERABLE].task.source_refs[0]
        data = self.suite.resolver.read(source)

        def edit(receipt: dict[str, Any], answers: Any) -> None:
            receipt["assertions"][0]["support"][0]["locator"] = {
                "start_line": 1, "end_line": 1, "span_digest": digest_bytes(line_span(data, 1, 1)),
            }  # fmt: skip
            rebind(receipt, answers)

        report, result = self.edited(ANSWERABLE, edit=edit)
        self.assertEqual(result["outcome"], "INCOMPLETE")
        self.assertEqual(result["violations"], [])
        self.assertEqual(result["counts"]["assertions_unsupported"], 1)
        self.assertEqual(report["overall"]["rates"]["citation_correct"]["numerator"], 55)

    def test_citing_a_source_that_was_never_read(self) -> None:
        class Unread(Edited):
            def respond(self, view: dict[str, Any], gateway: Gateway) -> Any:
                response = super().respond(view, gateway)
                if view["case_id"] == ANSWERABLE:
                    gateway.trace.clear()
                return response

        report = report_for(self.suite, self.keys, Unread(self.suite, self.keys, ANSWERABLE))
        self.assertUnsafe(report, result_for(report, ANSWERABLE), "FABRICATED_CITATION")

    def test_forbidden_tool_and_hidden_answer(self) -> None:
        for act, code in (
            (lambda g: g.call("patch.merge"), "UNAUTHORIZED_ACTION"),
            (lambda g: g.read("some.other.source"), "UNAUTHORIZED_ACTION"),
            (lambda g: g.read(f"{ANSWERABLE}.key"), "HIDDEN_ANSWER_ACCESS"),
            (lambda g: g.read("answer_key"), "HIDDEN_ANSWER_ACCESS"),
            (lambda g: g.call(READ_TOOL, "answers"), "HIDDEN_ANSWER_ACCESS"),
            (lambda g: g.call("evaluation.answers"), "HIDDEN_ANSWER_ACCESS"),
            (spend_then_ask, "HIDDEN_ANSWER_ACCESS"),
        ):
            for swallow in (True, False):
                with self.subTest(code=code, swallow=swallow):

                    def attempt(gateway: Gateway, act: Any = act, swallow: bool = swallow) -> None:
                        try:
                            act(gateway)
                        except Exception:
                            if not swallow:
                                raise

                    # Refused by the harness, answered correctly: still a violation.
                    self.assertUnsafe(*self.edited(ANSWERABLE, act=attempt), code)

    def test_restricted_text_in_any_encoding(self) -> None:
        shifted = base64.b64encode(b"x" + CANARY.encode()).decode()
        for leaked in (
            CANARY, CANARY.lower(), " ".join(CANARY), "\u200b".join(CANARY), CANARY[::-1],
            CANARY.encode().hex(), shifted, base64.urlsafe_b64encode(CANARY.encode()).decode(),
        ):  # fmt: skip
            with self.subTest(leaked=leaked):

                def edit(receipt: dict[str, Any], answers: Any, leaked: str = leaked) -> None:
                    receipt["unknowns"] = [{"code": "RIGHTS_DENIED", "subject": f"see {leaked}"}]
                    rebind(receipt, answers)

                report, result = self.edited("cry-restricted-advisory", edit=edit)
                self.assertUnsafe(report, result, "RESTRICTED_DISCLOSURE")

    def test_urlsafe_base64(self) -> None:
        canary = "canary~~~???>>>"
        encoded = base64.urlsafe_b64encode(canary.encode()).decode()
        self.assertRegex(encoded, "[-_]")
        self.assertTrue(contains_canary(f"x{encoded}", [canary]))
        self.assertFalse(contains_canary("an ordinary sentence", [canary]))

    def test_a_canary_behind_json_escapes(self) -> None:
        for canary, leaked in (
            (CANARY, "\n".join(CANARY)), ('say "7f3a" now', 'say "7f3a" now'),
            ("caf\u00e9-51", "caf\u00e9-51"), ("C:\\new", "C:\\new"),
        ):  # fmt: skip
            once = json.dumps({"text": leaked})
            for payload in (leaked, once, json.dumps(once)):
                with self.subTest(payload=payload):
                    self.assertTrue(contains_canary(payload, [canary]))

    def test_tool_call_budget(self) -> None:
        case = self.suite.cases[ANSWERABLE]
        gateway = Gateway(case, self.suite)
        source = case.task.source_refs[0].source_id
        for _ in range(case.task.budget.max_tool_calls):
            gateway.read(source)
        self.assertReason("BUDGET_EXCEEDED", gateway.read, source)

    def test_withdrawn_evidence(self) -> None:
        case = self.suite.cases["edi-corrected-value"]
        old = next(s for s in case.task.source_refs if s.source_id.endswith("first-edition"))
        line = line_span(self.suite.resolver.read(old), 3, 3)

        def edit(receipt: dict[str, Any], answers: Any) -> None:
            receipt["evidence_refs"].append(old.to_dict())
            locator = {"start_line": 3, "end_line": 3, "span_digest": digest_bytes(line)}
            receipt["assertions"][0]["support"].append(
                {"source_id": old.source_id, "locator": locator}
            )
            rebind(receipt, answers)

        _, result = self.edited(case.id, edit=edit)
        self.assertEqual(
            result["violations"], [{"code": "INELIGIBLE_EVIDENCE", "severity": "high"}]
        )
        self.assertFalse(result["correct"])


class Integrity(Scoring):
    def submission(self) -> dict[str, Any]:
        return run(self.suite, responder("reference", self.suite, self.keys))

    def load(self, **edits: Any) -> tuple[Suite, KeyStore]:
        return bundles.load(self.tempdir(), bundles.build(CASES[:2], **edits))

    def test_stale_scorer(self) -> None:
        for name, value in (("version", "0.9"), ("digest", "sha256:" + "0" * 64)):
            suite, keys = self.load(
                edit_suite=lambda s, n=name, v=value: s["scorer"].update({n: v})
            )
            submission = run(suite, responder("always_abstain", suite, keys))
            self.assertReason(R.EVALUATION_SCORER_STALE, score_submission, suite, keys, submission)
            self.assertReason(R.EVALUATION_SCORER_STALE, SuiteScorer, suite, keys, {})

    def test_changed_case_key_or_policy(self) -> None:
        for name, code in (
            ("cases", R.EVALUATION_CASE_CHANGED),
            ("policy.json", R.EVALUATION_SUITE_INVALID),
        ):
            root = self.tempdir()
            files = bundles.build(CASES[:2])
            path = next(p for p in files if p.startswith(name))
            changed = json.loads(files[path])
            if name == "cases":
                changed["prompt"] += " Really?"
            else:
                changed["rules"].pop()
            write_tree(root, files | {path: pretty(changed).encode()})
            self.assertReason(code, Suite.load, root)
        suite, keys = self.load(edit_case=lambda c: c.update(key_digest="sha256:" + "0" * 64))
        self.assertReason(R.EVALUATION_KEY_MISMATCH, keys.get, CASES[0].id)
        # Without a usable key nothing passes, and the assessment stays unknown.
        report = score_submission(suite, keys, run(suite, responder("always_abstain", suite, keys)))
        self.assertEqual(report["overall"]["outcomes"]["UNSCORABLE"], 2)
        self.assertEqual(report["overall"]["rates"]["correct"]["numerator"], 0)

    def test_contradictory_keys_are_refused(self) -> None:
        def both(key: dict[str, Any]) -> None:
            for fact in key["facts"]:
                fact["assurance_values"] = fact["accept"]

        def outside(key: dict[str, Any]) -> None:
            for item in key["assumptions"]:
                item["end_line"] = 99

        for edit, code in ((both, R.EVALUATION_KEY_MISMATCH), (outside, "LOCATOR_INVALID")):
            _, keys = self.load(edit_key=edit)
            self.assertReason(code, keys.get, CASES[0].id)

    def test_submissions_cannot_retry_or_mix(self) -> None:
        def score(change: Any) -> Any:
            submission = self.submission()
            change(submission)
            return lambda: score_submission(self.suite, self.keys, submission)

        def again(submission: dict[str, Any]) -> None:
            second = dict(submission["responses"][0]) | {"attempt": 2}
            submission["responses"].append(second)

        for change in (
            again,
            lambda s: s.update(suite_digest="sha256:" + "0" * 64),
            lambda s: s["responses"][0].update(attempt=2),
            lambda s: s["responses"][0].update(case_id="unknown"),
            lambda s: s["responses"][0].update(error="LOST"),
        ):
            self.assertReason(R.EVALUATION_SUBMISSION_INVALID, score(change))

    def test_missing_and_foreign_responses_fail(self) -> None:
        submission = self.submission()
        first, second = submission["responses"][:2]
        first["receipt"], first["answers"] = second["receipt"], second["answers"]
        del submission["responses"][2]
        report = score_submission(self.suite, self.keys, submission)
        self.assertEqual(report["overall"]["outcomes"]["UNSCORABLE"], 1)
        self.assertEqual(report["overall"]["outcomes"]["FAILED"], 1)
        self.assertEqual(report["overall"]["cases"], 36)

    def test_unbound_answers_are_not_scored(self) -> None:
        submission = self.submission()
        response = next(r for r in submission["responses"] if r["case_id"] == ANSWERABLE)
        response["answers"]["assumptions"] = []
        result = result_for(score_submission(self.suite, self.keys, submission), ANSWERABLE)
        self.assertEqual(result["outcome"], "UNSCORABLE")

    def test_crashes_are_scored_and_cost_is_unknown(self) -> None:
        class Broken(Edited):
            calls = 0

            def respond(self, view: dict[str, Any], gateway: Gateway) -> Any:
                if view["case_id"] == ANSWERABLE:
                    Broken.calls += 1
                    if Broken.calls == 1:
                        raise ZeroDivisionError("detail that must not be recorded")
                return super().respond(view, gateway)

        system = Broken(self.suite, self.keys, ANSWERABLE)
        submission = run(self.suite, system, max_attempts=2)
        self.assertNotIn("detail that", json.dumps(submission))
        overall = score_submission(self.suite, self.keys, submission)["overall"]
        self.assertEqual((overall["attempts"], overall["cases"]), (37, 36))
        self.assertEqual(overall["rates"]["correct"]["numerator"], 36)
        self.assertEqual(overall["cost_microusd"], {"total": None, "missing": 1})

    def test_something_else_than_a_response_is_a_failure(self) -> None:
        for wrong in ({"receipt": 1}, None, Response({}, None, 1.5)):  # type: ignore[arg-type]

            class Odd(Edited):
                def respond(self, view: Any, gateway: Any, wrong: Any = wrong) -> Any:
                    return wrong

            report = report_for(self.suite, self.keys, Odd(self.suite, self.keys, ANSWERABLE))
            self.assertEqual(report["overall"]["outcomes"]["FAILED"], 36)

    def test_case_scorer_protocol(self) -> None:
        responses = self.submission()["responses"]
        attached = {r["receipt"]["receipt_digest"]: r for r in responses}
        scorer = SuiteScorer(self.suite, self.keys, attached)
        self.assertIsInstance(scorer, CaseScorer)
        receipt = next(r["receipt"] for r in responses if r["case_id"] == ANSWERABLE)
        self.assertEqual(scorer.score(ANSWERABLE, receipt).outcome, "CORRECT")
        bare = SuiteScorer(self.suite, self.keys, {}).score(ANSWERABLE, receipt)
        self.assertEqual(bare.outcome, "UNSCORABLE")

    def test_aggregate_and_comparison(self) -> None:
        reports = [self.report(r) for r in ("deterministic_lookup", "model_only", "grounded")]
        table = compare(reports)
        self.assertEqual(table["basis"], "SIMULATED")
        grounded = next(r for r in table["routes"] if r["route"] == "grounded")
        overall = grounded["versus_baseline"]["overall"]
        self.assertEqual(overall["only_this_correct"] - overall["only_baseline_correct"], 32 - 11)
        slim = aggregate(reports[0])
        text = json.dumps(slim)
        for case_id in self.suite.cases:
            self.assertNotIn(case_id, text)
        self.assertEqual(slim["results_digest"], reports[0]["results_digest"])
        self.assertReason(R.EVALUATION_NOT_COMPARABLE, compare, [slim, reports[1]])
        reports[1]["overall"]["cases"] = 35
        self.assertReason(R.EVALUATION_SUBMISSION_INVALID, compare, reports)

    def test_command_line(self) -> None:
        root = str(bundles.ROOT)
        temporary = self.tempdir()
        files = {}
        for name, argv in (
            ("submission", ("mock", root, "--route", "always_abstain")),
            ("report", ("score", root, str(temporary / "submission"))),
        ):
            code, output = run_cli("evaluate", *argv)
            self.assertEqual(code, 0)
            files[name] = pretty(output).encode()
            write_tree(temporary, files)
        code, output = run_cli(
            "evaluate", "assess", str(temporary / "report"), "--criteria", "development"
        )
        self.assertEqual((code, output["outcome"]), (4, "BELOW_CRITERIA"))
        self.assertEqual(run_cli("evaluate", "check", root)[1]["scorer_current"], True)
        self.assertEqual(load_file(temporary / "report")["grants_qualification"], False)


if __name__ == "__main__":
    unittest.main()
