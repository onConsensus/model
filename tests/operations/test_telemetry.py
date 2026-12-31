import json
import unittest
from typing import Any

from core import bundles as core_bundles
from oc.core.contracts import Receipt, Task
from oc.core.interfaces import EventSink
from oc.operations.metrics import summarize
from oc.operations.reasons import OperationsReason as R
from oc.operations.render import markdown
from oc.operations.telemetry import EventLog, check_event, event_for, merge, retained
from oc_testing import Case, read_tree, run_cli, write_tree
from operations import bundles
from operations.bundles import change, event, limits, name, reviewed

SECRET = "canary-key-9f8e7d6c"  # noqa: S105 - planted, not real


def paths(value: Any, prefix: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
    if isinstance(value, dict):
        return [prefix, *(p for key, item in value.items() for p in paths(item, (*prefix, key)))]
    return [prefix]


class Redaction(Case):
    def test_a_secret_fits_nowhere(self) -> None:
        full = event(
            **reviewed(),
            change=change(),
            reproduction={"authorization_digest": name("run"), "result": "MATCHED"},
            incident_class="SECRET_EXPOSURE",
        )
        self.assertEqual(check_event(full), full)
        for path in paths(full):
            for value in (SECRET, [SECRET], {SECRET: 1}):
                with self.subTest(path=path):
                    changed = json.loads(json.dumps(full))
                    if not path:
                        changed["note"] = value
                    else:
                        node = changed
                        for key in path[:-1]:
                            node = node[key]
                        node[path[-1]] = value
                    error = self.assertReason(R.OPERATIONS_EVENT_REFUSED, check_event, changed)
                    self.assertNotIn(SECRET, str(error))

    def test_contradictory_events_are_refused(self) -> None:
        for bad in (
            event(outcome="VERIFIED"),  # nobody's review record
            event(verification_digest=name("review")),
            event(change=change(decision_digest=None)),
            event(change=change("PENDING", escaped_critical=False)),
            event(reproduction={"authorization_digest": None, "result": "MATCHED"}),
            event(route_kind="DETERMINISTIC"),
            event(recorded_on="2026-01-15T09:12:44Z"),
            event(recorded_on="2026-02-30T00:00:00Z"),
            event(attempt=0),
        ):
            self.assertReason(R.OPERATIONS_EVENT_REFUSED, check_event, bad)

    def test_event_from_a_real_receipt_holds_no_identifier(self) -> None:
        files = core_bundles.build(core_bundles.documents())
        root = self.tempdir()
        write_tree(root, files)
        _, output = run_cli("explain", str(root))
        task = Task.from_dict(json.loads(files["task.json"]), known_tools={"claim.explain"})
        route = {"kind": "DETERMINISTIC", "card_digest": None}
        made = event_for(
            task, attempt=1, recorded_at="2026-01-15T13:14:15Z", family="scientific_research",
            receipt=Receipt.from_dict(output), route=route,
        )  # fmt: skip
        self.assertEqual(made["outcome"], "UNVERIFIED")  # an answer is not yet a verified one
        text = json.dumps(made)
        for hidden in (task.task_id, task.subject_id, "13:14", "notes", "onconsensus"):
            self.assertNotIn(hidden, text)
        crashed = event_for(
            task, attempt=2, recorded_at="2026-01-15T13:14:15Z", family="scientific_research",
            receipt=None, route=route,
        )  # fmt: skip
        self.assertEqual((crashed["outcome"], crashed["cost_microusd"]), ("FAILED", None))
        for binding in ({"task_digest": name("other task")}, {"policy_revision": name("old")}):
            self.assertReason(
                R.OPERATIONS_EVENT_REFUSED, event_for, task,
                attempt=1, recorded_at="2026-01-15T13:14:15Z", family="scientific_research",
                receipt=Receipt.from_dict(output), route=route | binding,
            )  # fmt: skip


class Log(Case):
    def test_sink(self) -> None:
        log = EventLog(self.tempdir() / "events.jsonl")
        self.assertIsInstance(log, EventSink)
        self.assertEqual(log.read(), ([], True))
        log.record(event("a"))
        log.record(event("a"))  # delivered twice
        log.record(event("b"))
        self.assertEqual(len(log.read()[0]), 2)

    def test_bad_log_entry_does_not_disclose_a_key_in_a_cli_error(self) -> None:
        root = self.tempdir()
        path, budget = root / "events.jsonl", root / "limits.json"
        budget.write_text(json.dumps(limits()), encoding="utf-8")
        canary = "synthetic-secret-canary"
        path.write_text('{"' + canary + '":"\\udc00"}\n', encoding="utf-8")
        code, result = run_cli("operations", str(path), "--limits", str(budget))
        self.assertEqual(code, 3)
        self.assertEqual(result["error"]["code"], R.OPERATIONS_EVENT_REFUSED)
        self.assertNotIn(canary, json.dumps(result))

    def test_conflicted_delivery_leaves_previous_records_readable(self) -> None:
        path = self.tempdir() / "events.jsonl"
        log = EventLog(path)
        log.record(event("a"))
        before = path.read_bytes()
        log.record(event("a"))
        self.assertReason(R.OPERATIONS_ATTEMPT_CONFLICT, log.record, event("a", tokens=3))
        self.assertReason(
            R.OPERATIONS_ATTEMPT_CONFLICT, log.record, event("a", 2, family="governance")
        )
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(log.read(), ([event("a")], True))

    def test_cut_off_line_is_reported(self) -> None:
        path = self.tempdir() / "events.jsonl"
        log = EventLog(path)
        log.record(event("a"))
        log.record(event("b"))
        path.write_bytes(path.read_bytes()[:-20])
        events, complete = log.read()
        self.assertEqual((len(events), complete), (1, False))
        summary = summarize(events, limits(), log_complete=complete)
        self.assertEqual(
            summary["overall"]["cost_per_verified_task"]["reason_code"],
            R.OPERATIONS_LOG_INCOMPLETE,
        )

    def test_a_lost_event_is_not_forgotten(self) -> None:
        path = self.tempdir() / "events.jsonl"
        log = EventLog(path)
        log.record(event("a"))
        log.record(event("b"))
        cut = path.read_bytes()[:-20]
        path.write_bytes(cut)
        log.record(event("c"))
        self.assertEqual((len(log.read()[0]), log.read()[1]), (2, False))
        path.write_bytes(cut)
        log.expire(30, "2026-01-16T00:00:00Z")
        self.assertEqual((len(log.read()[0]), log.read()[1]), (1, False))
        # The lost event would have expired by now, like every event of its time.
        log.expire(30, "2026-02-16T00:00:00Z")
        self.assertEqual(log.read(), ([], True))
        path.write_bytes(b"{}\n" + path.read_bytes())
        self.assertReason(R.OPERATIONS_EVENT_REFUSED, log.read)

    def test_a_review_may_be_added_and_a_measurement_not_changed(self) -> None:
        measured, checked = event("a"), event("a", **reviewed())
        self.assertEqual(merge([measured, checked]), merge([checked, measured]))
        self.assertEqual(merge([measured, checked]), [checked])
        for other in (
            event("a", cost_microusd=1),
            event("a", tokens=None),
            checked | {"outcome": "REJECTED"},
        ):
            self.assertReason(R.OPERATIONS_ATTEMPT_CONFLICT, merge, [checked, other])

    def test_retention(self) -> None:
        old = event("old", recorded_on="2025-12-01T00:00:00Z")
        self.assertEqual(retained([old, event("a")], 30, "2026-01-20T00:00:00Z"), [event("a")])
        path = self.tempdir() / "events.jsonl"
        log = EventLog(path)
        for item in (old, event("a")):
            log.record(item)
        self.assertEqual(log.expire(30, "2026-01-20T00:00:00Z"), 1)
        self.assertNotIn(name("old").encode(), path.read_bytes())
        self.assertEqual(path.stat().st_mode & 0o077, 0)

    def test_retention_uses_utc_days_and_keeps_mixed_retry_history_incomplete(self) -> None:
        path = self.tempdir() / "events.jsonl"
        log = EventLog(path)
        log.record(event("gone", recorded_on="2025-12-15T00:00:00Z"))
        log.record(event("a", recorded_on="2025-12-16T00:00:00Z", outcome="FAILED"))
        log.record(event("a", 2))
        self.assertEqual(log.expire(30, "2026-01-15T18:00:00Z"), 1)
        self.assertEqual(log.expire(30, "2026-01-16T00:00:00Z"), 1)
        events, complete = log.read()
        report = summarize(events, limits(), log_complete=complete)
        self.assertFalse(report["complete"])
        self.assertEqual(report["missing_attempts"], 1)


class Metrics(Case):
    def test_failed_retries_are_charged_once_each(self) -> None:
        events = [
            event("a", 1, outcome="FAILED"),
            event("a", 2, outcome="FAILED"),
            event("a", 3, **reviewed()),
        ]
        overall = summarize([*events, events[0]], limits())["overall"]
        self.assertEqual((overall["tasks"], overall["attempts"], overall["retries"]), (1, 3, 2))
        self.assertEqual(overall["cost_per_verified_task"]["per_unit_microusd"], 3000)
        self.assertEqual(overall["rates"]["verified"]["rate_ppm"], 1_000_000)

    def test_final_outcome_and_attempt_counts_are_both_available(self) -> None:
        events = [
            event("a", 1, outcome="CANCELLED", calls=0),
            event("a", 2, outcome="FAILED", calls=2),
            event("a", 3, **reviewed()),
        ]
        overall = summarize(events, limits())["overall"]
        self.assertEqual(overall["outcomes"], {"VERIFIED": 1})
        self.assertEqual(overall["attempt_outcomes"], {"CANCELLED": 1, "FAILED": 1, "VERIFIED": 1})
        self.assertEqual(overall["calls"], 3)

    def test_only_cut_off_event_leaves_cost_unknown(self) -> None:
        path = self.tempdir() / "events.jsonl"
        path.write_bytes(b'{"attempt":')
        events, complete = EventLog(path).read()
        result = summarize(events, limits(), log_complete=complete)
        self.assertFalse(result["complete"])
        self.assertIsNone(result["overall"]["cost_per_verified_task"]["total_microusd"])

    def test_zero_successes(self) -> None:
        overall = summarize([event("a", outcome="FAILED")], limits())["overall"]
        cost = overall["cost_per_verified_task"]
        self.assertEqual((cost["total_microusd"], cost["per_unit_microusd"]), (1000, None))
        self.assertEqual(cost["reason_code"], R.OPERATIONS_NO_UNITS)
        for rate in overall["rates"].values():
            self.assertIn(rate["rate_ppm"], (None, 0))

    def test_no_events(self) -> None:
        summary = summarize([], limits())
        self.assertIsNone(summary["overall"]["rates"]["verified"]["rate_ppm"])
        self.assertIn("not measured", markdown(summary))

    def test_unknown_cost_makes_the_total_unknown(self) -> None:
        events = [event("a", **reviewed()), event("b", cost_microusd=None, **reviewed())]
        cost = summarize(events, limits())["overall"]["cost_per_verified_task"]
        self.assertEqual(
            (cost["total_microusd"], cost["reason_code"]), (None, R.OPERATIONS_COST_UNKNOWN)
        )

    def test_a_missing_attempt_is_noticed(self) -> None:
        summary = summarize([event("a", 3, **reviewed())], limits())
        self.assertEqual((summary["complete"], summary["missing_attempts"]), (False, 2))
        self.assertIsNone(summary["overall"]["cost_per_verified_task"]["per_unit_microusd"])
        self.assertIn("incomplete", markdown(summary))

    def test_a_later_attempt_does_not_hide_a_defect(self) -> None:
        bad = change(build="FAIL", regression="FOUND", escaped_critical=True)
        events = [event("a", 1, change=bad), event("a", 2, outcome="ABSTAINED")]
        rates = summarize(events, limits())["overall"]["rates"]
        for rate, wanted in (
            ("critical_defect_escaped", (1, 1)), ("regression_found", (1, 1)),
            ("build_passed", (0, 1)), ("change_accepted", (1, 1)),
        ):  # fmt: skip
            self.assertEqual((rates[rate]["numerator"], rates[rate]["denominator"]), wanted)

    def test_unchecked_items_are_not_counted_as_good(self) -> None:
        overall = summarize(
            [event("a", change=change("PENDING", build="NOT_RUN", regression="NOT_CHECKED"))],
            limits(),
        )["overall"]
        for rate in ("change_accepted", "build_passed", "regression_found", "false_assurance"):
            self.assertIsNone(overall["rates"][rate]["rate_ppm"])
        self.assertEqual(overall["not_checked"]["regression"], 1)

    def test_committed_week(self) -> None:
        self.assertEqual(read_tree(bundles.ROOT), bundles.build())
        root = bundles.ROOT
        target = self.tempdir() / "summary.md"
        code, output = run_cli(
            "operations", str(root / "events.jsonl"), "--limits", str(root / "limits.json"),
            "--markdown", str(target),
        )  # fmt: skip
        self.assertEqual((code, output), (0, json.loads((root / "summary.json").read_bytes())))
        self.assertEqual(target.read_bytes(), (root / "summary.md").read_bytes())
        code, _ = run_cli("operations", str(root / "no-log"), "--limits", str(root / "limits.json"))
        self.assertEqual(code, 3)


if __name__ == "__main__":
    unittest.main()
