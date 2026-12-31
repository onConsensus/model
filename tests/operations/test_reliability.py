"""Synthetic regressions for concurrent writers, exact accounting and maintenance."""

from concurrent.futures import ThreadPoolExecutor
from typing import Any

from oc.core.canonical import canonical_bytes, digest_object
from oc.core.errors import OcError
from oc.operations.control import Store
from oc.operations.health import health
from oc.operations.metrics import summarize, summarize_log
from oc.operations.reasons import OperationsReason as R
from oc.operations.telemetry import EventLog
from oc_testing import Case, run_cli
from operations.bundles import event, limits, name
from operations.test_control import NOW, POLICY, ControlCase, Crash, CrashingStore


class ConcurrentControl(ControlCase):
    def test_old_controller_cannot_restore_revoked_content_or_replace_a_charge(self) -> None:
        primary = self.controller()
        self.serve(primary, "fallback", "removed")
        # Give only the current generation a distinctive evidence source.
        self.serve(primary, "removed", kind="model")
        old = self.controller()
        primary.reserve(name("charged"), 1, NOW, cost_microusd=10, tokens=10)
        primary.settle(event("charged", cost_microusd=9, tokens=8))
        primary.revoke_source(name("source of removed"))
        self.assertFalse(old.may_serve())
        self.assertFalse(old.may_use_source(name("source of removed")))
        self.assertReason(R.OPERATIONS_WRITE_CONFLICT, old.kill, NOW)
        recovered = self.controller()
        self.assertEqual(recovered.state["spend"]["cost_microusd"], 9)
        self.assertFalse(recovered.may_use_source(name("source of removed")))

    def test_peer_stops_at_half_written_withdrawal(self) -> None:
        writer = CrashingStore(self.root)
        primary = self.controller(writer)
        fallback, _ = self.serve(primary, "fallback", "current")
        peer = self.controller()
        writer.left = 1
        self.assertRaises(Crash, primary.revoke_source, name("source of current"))
        self.assertFalse(peer.may_serve())
        self.assertFalse(peer.may_use_source(name("source of current")))
        current = self.controller()
        self.assertEqual(current.state["active"]["index"], fallback)
        self.assertFalse(current.may_use_source(name("source of current")))

    def test_open_limit_on_same_controller_is_atomic(self) -> None:
        controller = self.controller(max_open_attempts=1)
        self.serve(controller, "current")

        def attempt(i: int) -> str:
            try:
                controller.reserve(name(f"job-{i}"), 1, NOW, cost_microusd=10, tokens=10)
            except OcError as error:
                return str(error.code)
            return "accepted"

        with ThreadPoolExecutor(max_workers=4) as pool:
            outcomes = list(pool.map(attempt, range(4)))
        self.assertCountEqual(outcomes, ["accepted", *([R.OPERATIONS_BUDGET_EXCEEDED] * 3)])
        self.assertEqual(len(controller.state["spend"]["reservations"]), 1)

    def test_combined_memory_and_route_bound_settlement(self) -> None:
        knobs = {"require_route_binding": True, "max_reserved_memory_bytes": 100}
        controller = self.controller(**knobs)
        self.serve(controller, "index")
        self.serve(controller, "model", kind="model")
        sources = [name("source of index")]
        revisions = {"policy": POLICY, "index": name("index"), "model": name("model"),
                     "sources": digest_object("operations_sources", sources)}  # fmt: skip
        budget: dict[str, Any] = {"cost_microusd": 10, "tokens": 10, "peak_memory_bytes": 60}
        self.assertReason(R.OPERATIONS_GENERATION_STALE, controller.reserve, name("job"), 1,
                          NOW, **budget)  # fmt: skip
        bound = budget | {"revisions": revisions, "sources": sources}
        controller.reserve(name("job"), 1, NOW, **bound)
        self.assertReason(R.OPERATIONS_BUDGET_EXCEEDED, controller.reserve, name("other"), 1,
                          NOW, **bound)  # fmt: skip
        current = self.controller(**knobs)
        result = event("job", revisions=revisions, cost_microusd=9, tokens=8,
                       resources={"peak_memory_bytes": 50, "energy_millijoules": None})  # fmt: skip
        self.assertReason(
            R.OPERATIONS_GENERATION_STALE,
            current.settle,
            result | {"revisions": revisions | {"model": name("stale-model")}},
        )
        self.assertEqual(current.state["spend"]["cost_microusd"], 0)
        current.settle(result)
        self.assertEqual(current.state["spend"]["cost_microusd"], 9)
        current.reserve(name("other"), 1, NOW, **bound)

    def test_health_checks_the_exact_model_as_well_as_index(self) -> None:
        controller = self.controller()
        self.serve(controller, "current-index")
        self.serve(controller, "current-model", kind="model")
        index = name("current-index")
        valid = health(Store(self.root), limits(), POLICY, index_revision=index,
                       model_revision=name("current-model"))  # fmt: skip
        stale = health(Store(self.root), limits(), POLICY, index_revision=index,
                       model_revision=name("old-model"))  # fmt: skip
        self.assertEqual(valid["status"], "READY")
        self.assertEqual(stale["reason_codes"], [R.OPERATIONS_GENERATION_STALE])

    def test_accounting_report_reconciles_without_spending_or_exposing_digests(self) -> None:
        controller = self.controller()
        self.serve(controller, "current")
        controller.reserve(name("one"), 1, NOW, cost_microusd=10, tokens=10)
        before = controller.state
        path = self.root / "events.jsonl"
        log = EventLog(path)
        unavailable = health(Store(self.root), limits(), POLICY, events=log)
        self.assertIn(R.OPERATIONS_ACCOUNTING_REVIEW, unavailable["reason_codes"])
        log.record(event("one", cost_microusd=3, tokens=2))
        log.record(event("unreserved"))
        report = health(Store(self.root), limits(), POLICY, events=log)
        self.assertEqual(report["accounting"]["ready_to_settle"], 1)
        self.assertEqual(report["accounting"]["unreserved_events"], 1)
        self.assertIn(R.OPERATIONS_ACCOUNTING_REVIEW, report["reason_codes"])
        self.assertEqual(self.controller().state, before)
        self.assertNotIn(name("one"), canonical_bytes(report).decode())

    def test_health_refuses_when_control_changes_during_accounting(self) -> None:
        controller = self.controller()
        self.serve(controller, "current")

        class RevokedWhileReading(EventLog):
            def read(
                self,
                *,
                required: bool = False,
                max_bytes: int | None = None,
            ) -> tuple[list[dict[str, Any]], bool]:
                controller.revoke_source(name("source of current"))
                return super().read(required=required, max_bytes=max_bytes)

        path = self.root / "events.jsonl"
        path.touch()
        report = health(Store(self.root), limits(), POLICY, events=RevokedWhileReading(path))
        self.assertIn(R.OPERATIONS_RECOVERY_REQUIRED, report["reason_codes"])


class Maintenance(Case):
    def test_compaction_plan_is_read_only_and_preserves_summary(self) -> None:
        path = self.tempdir() / "telemetry"
        original = b"".join(canonical_bytes(item) + b"\n" for item in (event(), event()))
        path.write_bytes(original)
        log = EventLog(path)
        config = limits()
        expected = summarize_log(log, config)
        observed, complete = log.read()
        self.assertEqual(expected, summarize(observed, config, log_complete=complete))
        plan = log.maintain()
        self.assertEqual(plan["redundant_deliveries"], 1)
        self.assertEqual(path.read_bytes(), original)
        applied = log.maintain(apply=True)
        self.assertEqual(applied["bytes_after"], plan["bytes_after"])
        self.assertEqual(path.stat().st_size, len(original) // 2)
        self.assertEqual(summarize_log(log, config), expected)

    def test_repair_keeps_loss_and_uses_an_explicit_cutoff(self) -> None:
        path = self.tempdir() / "telemetry"
        log = EventLog(path)
        log.record(event("one"))
        with path.open("ab") as stream:
            stream.write(b'{"truncated":')
        self.assertReason(R.OPERATIONS_LOG_INCOMPLETE, log.maintain, apply=True)
        plan = log.maintain(as_of=NOW)
        self.assertTrue(plan["torn_tail"])
        self.assertEqual(plan["loss_markers"], 1)
        code, applied = run_cli("operations-maintain", str(path), "--apply", "--as-of", NOW)
        self.assertEqual(code, 4)
        self.assertEqual(applied["loss_markers"], 1)
        self.assertEqual(log.read()[1], False)

    def test_compaction_cannot_lose_concurrent_deliveries(self) -> None:
        path = self.tempdir() / "telemetry"
        EventLog(path).record(event("seed"))

        def delivery(i: int) -> None:
            log = EventLog(path)
            log.record(event(f"job-{i}"))
            log.maintain(apply=True)
            log.record(event(f"job-{i}"))

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(delivery, range(8)))
        events, complete = EventLog(path).read()
        self.assertTrue(complete)
        self.assertEqual(len(events), 9)

    def test_report_size_limit_refuses_before_parsing(self) -> None:
        path = self.tempdir() / "telemetry"
        path.write_bytes(b"this is not an event")
        self.assertReason(R.OPERATIONS_REPORT_LIMIT, summarize_log, EventLog(path),
                          limits(max_report_bytes=1))  # fmt: skip

    def test_latency_diagnostic_uses_complete_measurements(self) -> None:
        max_latency = limits(max_p95_duration_ms=750)
        self.assertEqual(summarize([], max_latency)["latency_check"]["status"], "UNKNOWN")
        self.assertEqual(
            summarize([event(duration_ms=700)], max_latency)["latency_check"]["status"], "UNKNOWN"
        )
        quick = [event(f"job-{i}", duration_ms=700) for i in range(20)]
        slow = [item | {"duration_ms": 900} for item in quick]
        self.assertEqual(summarize(quick, max_latency)["latency_check"]["status"], "WITHIN_LIMIT")
        self.assertEqual(summarize(slow, max_latency)["latency_check"]["status"], "DEGRADED")
        missing = [*quick, event("other", duration_ms=None)]
        self.assertEqual(summarize(missing, max_latency)["latency_check"]["status"], "UNKNOWN")
