"""Comparisons of one attempt with its source."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from typing import Any

import oc_testing
from oc.core.canonical import canonical_bytes
from oc.replication.compare import Label, compare, record_digest
from replication import attempts


def codes(report: dict[str, Any], required: bool = True) -> set[str]:
    return {i["code"] for i in report["findings"] if i["code"] and i["required"] is required}


def subjects(report: dict[str, Any]) -> set[str]:
    return {i["subject"] for i in report["findings"] if i["code"]}


class CompareCase(oc_testing.Case):
    def changed(
        self,
        change: Callable[[attempts.Pair], Any],
        label: str = "INDEPENDENT_REPLICATION",
        seal: bool = True,
    ) -> dict[str, Any]:
        """The report after `change`. With `seal`, all digests are made to fit again."""
        pair = attempts.pair(label)
        change(pair)
        return (pair.seal() if seal else pair).report()

    def refuses(
        self, code: str, change: Callable[[attempts.Pair], Any], subject: str, **options: Any
    ) -> dict[str, Any]:
        report = self.changed(change, **options)
        self.assertEqual((report["verdict"], codes(report)), ("FAIL", {code}))
        self.assertIn(subject, subjects(report))
        self.assertNotIn(report["outcome"], ("AGREES", "DISAGREES"))
        return report


class LabelTest(CompareCase):
    def test_every_label_can_be_earned(self) -> None:
        for label in Label:
            report = attempts.pair(label.value).report()
            self.assertEqual(
                (report["label"], report["verdict"], report["outcome"]),
                (label.value, "PASS", "AGREES"),
            )

    def test_a_stronger_name_than_earned(self) -> None:
        for planned, earned in (
            ("INDEPENDENT_REPLICATION", "SAME_SOURCE_REPLAY"),
            ("INDEPENDENT_REPLICATION", "FRESH_REPEAT"),
            ("INDEPENDENT_RECOUNT", "ALTERNATIVE_IMPLEMENTATION"),
        ):
            pair = attempts.pair(earned)
            pair.request["planned_label"] = planned
            report = pair.seal().report()
            self.assertEqual(report["label"], earned)
            self.assertEqual(codes(report), {"REPLICATION_LABEL_NOT_EARNED"})
            self.assertEqual(report["outcome"], "NOT_EVALUABLE")

    def label(self, change: Callable[[dict[str, Any]], Any], start: str) -> str:
        return str(self.changed(lambda p: change(p.attempt), start)["label"])

    def test_what_independence_needs(self) -> None:
        full = "INDEPENDENT_REPLICATION"

        def same_controller(attempt: dict[str, Any]) -> None:
            attempt["operator"]["controller"] = attempts.AUTHOR

        def service(attempt: dict[str, Any]) -> None:
            attempt["operator"]["kind"] = "service"

        def same_account(attempt: dict[str, Any]) -> None:
            attempt["environment"]["controller"] = attempts.AUTHOR

        def derived(attempt: dict[str, Any]) -> None:
            attempt["implementation"]["derived_from_source"] = True

        for change in (same_controller, service, same_account, derived):
            self.assertEqual(self.label(change, full), "FRESH_REPEAT", change.__name__)
        self.assertEqual(
            self.label(lambda a: a["data"].update(seeds=["seed-1", "seed-2"]), full),
            "ALTERNATIVE_IMPLEMENTATION",
            "one shared seed is enough to make them not fresh",
        )
        self.assertEqual(self.label(derived, "ALTERNATIVE_IMPLEMENTATION"), "SAME_SOURCE_REPLAY")
        self.assertEqual(self.label(service, "INDEPENDENT_RECOUNT"), "ALTERNATIVE_IMPLEMENTATION")
        self.assertEqual(self.label(derived, "INDEPENDENT_RECOUNT"), "SAME_SOURCE_REPLAY")

    def test_new_inputs_allow_the_same_program(self) -> None:
        def change(pair: attempts.Pair) -> None:
            for item in (pair.request, pair.attempt):
                item["data"] |= {"inputs": [attempts.digest("new data")], "seeds": ["seed-1"]}
            pair.request["implementation"]["separate"] = False
            pair.attempt["implementation"] = copy.deepcopy(pair.source["implementation"])

        report = self.changed(change)
        self.assertEqual((report["label"], report["verdict"]), ("INDEPENDENT_REPLICATION", "PASS"))
        self.assertEqual(report["limitations"], ["shared implementation", "shared seeds"])

        def unrecorded(pair: attempts.Pair) -> None:
            change(pair)
            for item in (pair.request, pair.source, pair.attempt):
                item["data"]["seeds"] = []

        report = self.changed(unrecorded)
        self.assertIn("seeds not recorded on both sides", report["limitations"])

    def test_inputs_nobody_recorded_are_not_new(self) -> None:
        report = self.changed(lambda p: p.source["data"].update(inputs=[], seeds=[]))
        self.assertEqual(report["label"], "ALTERNATIVE_IMPLEMENTATION")
        self.assertIn("inputs not recorded on both sides", report["limitations"])

    def test_successful_ci_is_only_a_replay(self) -> None:
        def ci(pair: attempts.Pair) -> None:
            service = {
                "identity_ref": "synthetic-service",
                "kind": "service",
                "controller": attempts.AUTHOR,
            }
            pair.request["operator"] = "synthetic-service"
            pair.attempt |= {"operator": service, "ci_conclusion": "success"}
            pair.attempt["environment"]["controller"] = attempts.AUTHOR

        report = self.changed(ci, "SAME_SOURCE_REPLAY")
        self.assertEqual((report["verdict"], report["label"]), ("PASS", "SAME_SOURCE_REPLAY"))
        self.assertIn("not operated by a person", report["limitations"])
        self.assertIn("cannot be called a replication", report["next_reviewer"]["task"])


class RefusalTest(CompareCase):
    def test_source_controls_attempt_host(self) -> None:
        pair = attempts.source_controlled_host()
        report = pair.report()
        self.assertEqual((report["label"], report["verdict"]), ("FRESH_REPEAT", "FAIL"))
        self.assertFalse(report["independence"]["environment"])
        self.assertEqual(
            codes(report), {"REPLICATION_PLAN_CHANGED", "REPLICATION_LABEL_NOT_EARNED"}
        )

        pair.source["operator"] = attempts.AGENT
        pair.attempt["environment"]["controller"] = attempts.AGENT["identity_ref"]
        self.assertFalse(pair.seal().report()["independence"]["environment"])

    def test_account_reused_under_new_controller(self) -> None:
        pair = attempts.pair()
        pair.source["operator"] = attempts.AGENT | {"identity_ref": attempts.OTHER}
        report = pair.seal().report()
        self.assertFalse(report["independence"]["operator"])
        self.assertIn("REPLICATION_SELF", codes(report))

    def test_self_replication(self) -> None:
        def change(pair: attempts.Pair) -> None:
            pair.request["operator"] = attempts.AUTHOR
            pair.attempt["operator"] = attempts.person(attempts.AUTHOR)

        report = self.changed(change)
        self.assertEqual(codes(report), {"REPLICATION_SELF", "REPLICATION_LABEL_NOT_EARNED"})

        def second_account(pair: attempts.Pair) -> None:
            pair.request["operator"] = attempts.AGENT["identity_ref"]
            pair.attempt["operator"] = attempts.AGENT

        self.assertIn("REPLICATION_SELF", codes(self.changed(second_account)))
        # Repeating one's own run is fine when it is called that.
        self.assertEqual(self.changed(change, "FRESH_REPEAT")["verdict"], "PASS")

    def test_identical_receipt(self) -> None:
        def same(pair: attempts.Pair) -> None:
            pair.attempt = copy.deepcopy(pair.source)

        report = self.changed(same, seal=False)
        self.assertIn("REPLICATION_SAME_RECEIPT", codes(report))
        self.assertIn("REPLICATION_EVIDENCE_REUSED", codes(report))
        self.refuses(
            "REPLICATION_SAME_RECEIPT", lambda p: p.attempt.update(attempt_id="source"), "source"
        )

    def test_reused_evidence(self) -> None:
        code = "REPLICATION_EVIDENCE_REUSED"
        old = attempts.source()["evidence"][0]
        self.refuses(code, lambda p: p.attempt["evidence"].append(old), old)
        report = self.changed(lambda p: p.attempt["environment"].update(run_id="9000000001"))
        self.assertIn(code, codes(report))
        self.assertIs(report["independence"]["environment"], False)

    def test_identical_result_from_other_seeds(self) -> None:
        same = attempts.source()["result_digest"]
        report = self.changed(lambda p: p.attempt.update(result_digest=same))
        self.assertEqual(
            (report["verdict"], codes(report)), ("UNKNOWN", {"REPLICATION_RESULT_IDENTICAL"})
        )
        report = self.changed(lambda p: p.attempt.update(result_digest=same), "SAME_SOURCE_REPLAY")
        self.assertEqual(report["verdict"], "PASS", "a replay should give the same bytes")

    def test_repackaging_a_shared_raw_output_requires_review(self) -> None:
        pair = attempts.pair()
        pair.attempt["data"]["output_digest"] = pair.source["data"]["output_digest"]
        report = pair.report()
        self.assertEqual((report["verdict"], report["outcome"]), ("UNKNOWN", "NOT_EVALUABLE"))
        self.assertEqual(codes(report), {"REPLICATION_RESULT_IDENTICAL"})
        self.assertIn("output_digest", subjects(report))

    def test_recount_of_something_else(self) -> None:
        code, label = "REPLICATION_TARGET_MISMATCH", "INDEPENDENT_RECOUNT"
        other = {"output_digest": attempts.digest("other")}
        self.refuses(
            code, lambda p: p.attempt["data"].update(other), "recorded output", label=label
        )

        def nothing(pair: attempts.Pair) -> None:
            for item in (pair.source, pair.attempt):
                item["data"]["output_digest"] = None

        self.refuses(code, nothing, "recorded output", label=label)

    def test_tolerance_changed_after_observation(self) -> None:
        def widen(pair: attempts.Pair) -> None:
            pair.request["tolerances"][0]["limit"] = "9"

        report = self.changed(widen, seal=False)
        self.assertEqual(
            codes(report), {"REPLICATION_REQUEST_CHANGED", "REPLICATION_NOT_AUTHORIZED"}
        )
        self.assertEqual(report["metrics"][0]["delta"], "0.10")
        self.assertIsNone(report["metrics"][0]["within"])

        def cover_up(pair: attempts.Pair) -> None:
            widen(pair)
            pair.attempt["request_digest"] = record_digest("request", pair.request)

        # The owner's authorization still names the original request.
        self.refuses("REPLICATION_NOT_AUTHORIZED", cover_up, "another request", seal=False)

    def test_request_after_the_start(self) -> None:
        started = attempts.pair().attempt["started_at"]
        report = self.changed(lambda p: p.request.update(frozen_at=started))
        self.assertIn("REPLICATION_FROZEN_LATE", codes(report))

    def test_records_that_do_not_belong_together(self) -> None:
        code = "REPLICATION_TARGET_MISMATCH"

        def other_source(pair: attempts.Pair) -> None:
            pair.source["metrics"][0]["value"] = "-1.45"

        self.refuses(code, other_source, "source", seal=False)
        self.refuses(code, lambda p: p.attempt.update(study="synthetic-other"), "study")
        backwards = {"completed_at": "2026-02-02T12:00:00Z"}
        self.refuses("REPLICATION_TIME_INVALID", lambda p: p.attempt.update(backwards), "attempt")
        instant = {"completed_at": attempts.pair().attempt["started_at"]}
        self.assertEqual(self.changed(lambda p: p.attempt.update(instant))["verdict"], "PASS")

    def test_plan_not_followed(self) -> None:
        code = "REPLICATION_PLAN_CHANGED"
        for change, subject in (
            (lambda p: p.request["data"].update(seeds=["seed-3"]), "seeds"),
            (lambda p: p.request["data"].update(inputs=[]), "inputs"),
            (lambda p: p.request["data"].update(basis="recorded_output"), "basis"),
            (
                lambda p: p.request["implementation"].update(digest=attempts.digest("x")),
                "implementation",
            ),
            (lambda p: p.request["cases"].update(planned=40), "cases planned"),
            (
                lambda p: p.request["cases"].update(ledger_digest=attempts.digest("x")),
                "cases ledger_digest",
            ),
        ):
            self.refuses(code, change, subject)
        for member, subject in (
            ("implementation", "separate implementation"),
            ("environment", "independent environment"),
        ):

            def shared(pair: attempts.Pair, member: str = member) -> None:
                pair.attempt[member] = copy.deepcopy(pair.source[member])

            self.assertIn(subject, subjects(self.changed(shared)))
        same = attempts.pair().attempt["implementation"]["digest"]
        report = self.changed(lambda p: p.request["implementation"].update(digest=same))
        self.assertEqual(report["verdict"], "PASS")

    def test_operator(self) -> None:
        code = "REPLICATION_OPERATOR_CHANGED"
        third = attempts.person("synthetic-third")
        self.refuses(code, lambda p: p.attempt.update(operator=third), third["identity_ref"])
        borrowed = {"controller": "synthetic-third"}
        self.refuses(code, lambda p: p.attempt["operator"].update(borrowed), "controller")

    def test_owner_only_task(self) -> None:
        code = "REPLICATION_OWNER_ONLY"
        self.refuses(code, lambda p: p.request.update(owner_only=True), attempts.OTHER)

        def agent(pair: attempts.Pair) -> None:
            operator = {"identity_ref": attempts.OWNER, "kind": "agent"}
            pair.request |= {"owner_only": True, "operator": attempts.OWNER}
            pair.attempt["operator"] = operator | {"controller": attempts.OWNER}

        self.assertIn(code, codes(self.changed(agent)))

        def owner(pair: attempts.Pair) -> None:
            pair.request |= {"owner_only": True, "operator": attempts.OWNER}
            pair.attempt["operator"] = attempts.person(attempts.OWNER)

        self.assertEqual(self.changed(owner)["verdict"], "PASS")

    def test_authorization(self) -> None:
        code = "REPLICATION_NOT_AUTHORIZED"
        start = attempts.pair().attempt["started_at"]
        for values, subject in (
            ({"kind": "agent"}, "not a person"),
            ({"authorized_by": attempts.OTHER}, "not the owner"),
            ({"authorized_at": "2026-01-31T00:00:00Z"}, "before the request"),
            ({"authorized_at": "2026-02-03T00:00:01Z"}, "after the start"),
            ({"expires": start}, "expired"),
        ):
            self.refuses(code, lambda p, v=values: p.authorization.update(v), subject)
        for values in ({"authorized_at": start}, {"authorized_at": "2026-02-01T00:00:00Z"}):
            report = self.changed(lambda p, v=values: p.authorization.update(v))
            self.assertEqual(report["verdict"], "PASS")
        report = self.changed(lambda p: setattr(p, "authorization", None))
        self.assertEqual((report["verdict"], codes(report)), ("UNKNOWN", {code}))
        self.assertIsNone(report["authorization_digest"])
        self.assertTrue(all(item["within"] is None for item in report["metrics"]))


class CoverageTest(CompareCase):
    def test_incomplete_runs(self) -> None:
        missing = {"completed": 40, "missing": ["two-d07"]}
        for change in (
            lambda p: p.attempt.update(state="PARTIAL"),
            lambda p: p.attempt.update(result_digest=None),
            lambda p: p.attempt.update(ci_conclusion="failure"),
            lambda p: p.attempt["cases"].update(missing),
            lambda p: p.attempt["cases"].update(completed=40, failed=1),
            lambda p: p.attempt["cases"].update(completed=0, excluded=41),
        ):
            report = self.refuses("REPLICATION_INCOMPLETE", change, "attempt")
            self.assertEqual(report["outcome"], "INCOMPLETE")
            self.assertEqual(report["next_reviewer"]["role"], "operator")
            self.assertTrue(all(item["delta"] for item in report["metrics"]), "still shown")
        report = self.refuses(
            "REPLICATION_SOURCE_INCOMPLETE", lambda p: p.source.update(state="FAILED"), "source"
        )
        self.assertEqual(report["outcome"], "NOT_EVALUABLE")

    def test_counts_that_do_not_add_up(self) -> None:
        code = "REPLICATION_CASES_INCONSISTENT"
        self.refuses(code, lambda p: p.attempt["cases"].update(completed=40), "attempt")
        self.refuses(code, lambda p: p.source["cases"].update(completed=42), "source")
        twice = {"completed": 39, "missing": ["a", "a"]}
        self.refuses(code, lambda p: p.attempt["cases"].update(twice), "attempt")

    def test_exclusions_are_disclosed(self) -> None:
        for side in ("source", "attempt"):
            counts = {"completed": 40, "excluded": 1}
            report = self.changed(lambda p, s=side, c=counts: getattr(p, s)["cases"].update(c))
            self.assertEqual(report["verdict"], "PASS")
            self.assertIn("excluded cases", report["limitations"])
            self.assertNotIn("inputs not recorded on both sides", report["limitations"])

    def test_deviations_are_kept(self) -> None:
        deviation = {"what": "one machine was replaced", "affects": ["served"]}
        report = self.changed(lambda p: p.attempt["deviations"].append(deviation))
        self.assertEqual((report["verdict"], report["deviations"]), ("PASS", [deviation]))
        self.assertEqual(codes(report, False), {"REPLICATION_DEVIATION"})
        self.assertIn("deviations from the request", report["limitations"])


class DifferenceTest(CompareCase):
    def delta(self, kind: str, limit: str, value: str, source: str = "-1.50") -> tuple[Any, Any]:
        def change(pair: attempts.Pair) -> None:
            pair.request["tolerances"][0] |= {"kind": kind, "limit": limit}
            pair.source["metrics"][0]["value"] = source
            pair.attempt["metrics"][0]["value"] = value

        report = self.changed(change)
        found = report["metrics"][0]
        self.assertEqual(report["outcome"], "AGREES" if found["within"] else "DISAGREES")
        self.assertEqual(report["verdict"], "PASS", "disagreement is a valid finding")
        return found["delta"], found["within"]

    def test_tolerances(self) -> None:
        self.assertEqual(self.delta("absolute", "0.25", "-1.25"), ("0.25", True))
        self.assertEqual(self.delta("absolute", "0.25", "-1.75"), ("-0.25", True))
        self.assertEqual(self.delta("absolute", "0.25", "-1.2499"), ("0.2501", False))
        self.assertEqual(self.delta("relative", "0.1", "-1.35"), ("0.15", True))
        self.assertEqual(self.delta("relative", "0.1", "-1.34"), ("0.16", False))
        self.assertEqual(self.delta("relative", "0.1", "0.01", "0"), ("0.01", False))
        self.assertEqual(self.delta("exact", "5", "-1.5"), ("0.00", True))
        self.assertEqual(self.delta("exact", "5", "-1.51"), ("-0.01", False))
        # Decimal places that a binary fraction would lose.
        tiny = "-1.500000000000000000000000000001"
        self.assertEqual(
            self.delta("exact", "0", tiny), ("-0.000000000000000000000000000001", False)
        )

    def test_opposite_conclusions_disagree_within_tolerance(self) -> None:
        report = self.changed(lambda p: p.attempt.update(conclusion="REFUTED"))
        self.assertTrue(all(item["within"] for item in report["metrics"]))
        self.assertEqual((report["outcome"], report["conclusion"]["same"]), ("DISAGREES", False))
        self.assertEqual(report["next_reviewer"]["role"], "scientific_reviewer")
        report = self.changed(lambda p: p.attempt.update(conclusion=None))
        self.assertEqual((report["outcome"], report["conclusion"]["same"]), ("NOT_EVALUABLE", None))
        self.assertIn("REPLICATION_CONCLUSION_MISSING", codes(report))
        self.assertIn("no conclusion to compare", report["limitations"])

    def test_missing_and_unplanned_metrics(self) -> None:
        for side in ("source", "attempt"):
            report = self.changed(lambda p, s=side: getattr(p, s)["metrics"].pop())
            self.assertEqual(
                (report["verdict"], codes(report)), ("UNKNOWN", {"REPLICATION_METRIC_MISSING"})
            )
            self.assertIsNone(report["metrics"][1]["within"])
        extra = {"metric": "idle time", "unit": "minutes", "value": "3"}
        report = self.changed(lambda p: p.attempt["metrics"].append(extra))
        self.assertEqual((report["verdict"], report["unplanned_metrics"]), ("PASS", ["idle time"]))

    def test_units(self) -> None:
        self.refuses(
            "REPLICATION_UNIT_CHANGED",
            lambda p: p.attempt["metrics"][0].update(unit="seconds"),
            "mean-wait",
        )
        pair = attempts.pair()
        pair.attempt["metrics"].append(pair.attempt["metrics"][0])
        self.assertReason("DUPLICATE_ID", pair.seal().report)

    def test_the_people_involved_cannot_review(self) -> None:
        report = attempts.failed().report()
        self.assertEqual(report["next_reviewer"]["must_not_be"], [attempts.AUTHOR, attempts.OTHER])

    def test_records_are_not_changed(self) -> None:
        pair = attempts.pair()
        before = copy.deepcopy(vars(pair))
        self.assertEqual(canonical_bytes(pair.report()), canonical_bytes(pair.report()))
        self.assertEqual(vars(pair), before)

    def test_invalid_records(self) -> None:
        pair = attempts.pair()
        pair.attempt["started_at"] = "2026-02-30T00:00:00Z"
        self.assertReason("INVALID_TIMESTAMP", pair.report)
        self.assertReason("SCHEMA_INVALID", compare, {}, {}, {})
        # A name the review ledger cannot hold would never match a confirmer.
        pair = attempts.pair()
        pair.attempt["operator"]["controller"] = "Person:Other"
        self.assertReason("SCHEMA_INVALID", pair.report)


class CommandTest(oc_testing.Case):
    def run_compare(self, name: str, authorized: bool = True) -> tuple[int, dict[str, Any]]:
        folder = attempts.FIXTURE / name
        source = (
            folder / "source.json"
            if name == "source-controlled-host"
            else attempts.FIXTURE / "source.json"
        )
        paths = [source, folder / "request.json", folder / "attempt.json"]
        options = ["--authorization", str(folder / "authorization.json")] if authorized else []
        return oc_testing.run_cli("replication", "compare", *map(str, paths), *options)

    def test_fixture_matches_its_generator(self) -> None:
        self.assertEqual(oc_testing.read_tree(attempts.FIXTURE), attempts.fixture())

    def test_compare(self) -> None:
        for name, expected in (
            ("agrees", 0),
            ("disagrees", 0),
            ("incomplete", 3),
            ("source-controlled-host", 3),
        ):
            code, report = self.run_compare(name)
            stored = json.loads((attempts.FIXTURE / name / "report.json").read_text())
            self.assertEqual((code, report), (expected, stored))
        self.assertEqual(self.run_compare("agrees", authorized=False)[0], 4)
