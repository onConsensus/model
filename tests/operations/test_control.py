import unittest
from collections.abc import Mapping, Sequence
from typing import Any

from core import bundles as core_bundles
from oc.core.canonical import loads, pretty
from oc.core.contracts import Task
from oc.core.interfaces import HumanDecision
from oc.core.offline import SnapshotPolicy
from oc.operations import control
from oc.operations.control import Controller, Store, reinstatement_subject
from oc.operations.health import health
from oc.operations.incidents import INCIDENTS, check_outbound, classify, replay_incident
from oc.operations.reasons import OperationsReason as R
from oc_testing import Case, run_cli
from operations.bundles import event, limits, name

NOW = "2026-01-15T12:00:00Z"
POLICY = name("policy")


class Reviews:
    """An invented registry. It returns decisions only for the exact subject."""

    def __init__(self) -> None:
        self.held: list[HumanDecision] = []

    def approve(self, kind: str, subject: str, **changes: Any) -> str:
        members: dict[str, Any] = {
            "receipt_digest": name(f"decision {len(self.held)}"),
            "subject_digest": subject,
            "decision_type": kind,
            "role": "operator",
            "identity_ref": "synthetic-person",
            "decided_at": "2026-01-15T11:00:00Z",
            "expires": None,
        }
        self.held.append(HumanDecision(**(members | changes)))
        return self.held[-1].receipt_digest

    def decisions(self, subject_digest: str, as_of: str) -> Sequence[HumanDecision]:
        return [item for item in self.held if item.subject_digest == subject_digest]


class Crash(Exception):
    pass


class CrashingStore(Store):
    """Stops the program before the nth file write, counted from `arm`."""

    left: int | None = None

    def _write(self, name: str, document: Mapping[str, Any]) -> None:
        if self.left is not None:
            if self.left == 0:
                raise Crash
            self.left -= 1
        super()._write(name, document)


class ControlCase(Case):
    def setUp(self) -> None:
        self.root = self.tempdir()
        self.reviews = Reviews()

    def controller(self, store: Store | None = None, **changes: Any) -> Controller:
        return Controller(store or Store(self.root), limits(**changes), POLICY, self.reviews)

    def generation(self, label: str, kind: str = "index", **changes: Any) -> dict[str, Any]:
        checks = [{"check": c, "outcome": "PASS"} for c in sorted(control.REQUIRED_CHECKS)]
        return {
            "schema_version": "1.0",
            "kind": kind,
            "revision": name(label),
            "policy_revision": POLICY,
            "sources": [name(f"source of {label}"), name("shared source")],
            "checks": checks,
        } | changes

    def serve(self, controller: Controller, *labels: str, kind: str = "index") -> list[str]:
        digests = []
        for label in labels:
            digest = controller.admit(self.generation(label, kind))
            self.reviews.approve(control.ACTIVATION, digest)
            controller.activate(digest, NOW)
            digests.append(digest)
        return digests

    def restart(self, controller: Controller) -> None:
        for subject in controller.restart_subjects():
            self.reviews.approve(control.RESTART, subject)
            controller.acknowledge(subject, NOW)


class Generations(ControlCase):
    def test_nothing_serves_until_a_person_activates_it(self) -> None:
        controller = self.controller()
        self.assertFalse(controller.may_serve())
        digest = controller.admit(self.generation("one"))
        self.assertReason(R.OPERATIONS_DECISION_MISSING, controller.activate, digest, NOW)
        for wrong in (
            {"role": "author"},
            {"expires": "2026-01-15T11:30:00Z"},
            {"decided_at": "2026-01-16T00:00:00Z"},
        ):
            self.reviews.approve(control.ACTIVATION, digest, **wrong)
        self.reviews.approve(control.RESTART, digest)
        self.assertReason(R.OPERATIONS_DECISION_MISSING, controller.activate, digest, NOW)
        self.reviews.approve(control.ACTIVATION, digest)
        controller.activate(digest, NOW)
        self.assertTrue(controller.may_serve())

    def test_invalid_generations_are_quarantined(self) -> None:
        good = self.generation("one")["checks"]
        for number, checks in enumerate(
            ([], good[:-1], [*good[:-1], good[-1] | {"outcome": "UNKNOWN"}],
             [*good, good[0] | {"outcome": "FAIL"}])
        ):  # fmt: skip
            controller = self.controller()
            digest = controller.admit(self.generation(f"bad {number}", checks=checks))
            self.reviews.approve(control.ACTIVATION, digest)
            self.assertReason(R.OPERATIONS_GENERATION_INELIGIBLE, controller.activate, digest, NOW)
            # A decision cannot replace a check that never passed.
            item = controller.state["generations"][-1]
            self.reviews.approve(control.REINSTATEMENT, reinstatement_subject(item))
            self.assertReason(R.OPERATIONS_GENERATION_UNVERIFIED, controller.reinstate, digest, NOW)

    def test_a_later_quarantine_does_not_hide_a_failed_check(self) -> None:
        def contain(controller: Controller, digest: str) -> None:
            seen = event()
            seen["revisions"] = seen["revisions"] | {"index": name("bad")}
            controller.contain("INVALID_GENERATION", [seen], NOW)

        def quarantine(controller: Controller, digest: str) -> None:
            controller.quarantine(digest, "OPERATIONS_INCIDENT")

        def forget(controller: Controller, digest: str) -> None:
            pass

        for block in (contain, quarantine, forget):
            with self.subTest(block=block.__name__):
                self.root = self.tempdir()
                controller = self.controller()
                controller.admit(self.generation("good"))
                backup = (self.root / "control.json").read_bytes() if block is forget else None
                bad = controller.admit(self.generation("bad", checks=[]))
                block(controller, bad)
                if backup is not None:
                    (self.root / "control.json").write_bytes(backup)
                    controller = self.controller()
                    controller.admit(self.generation("bad", checks=[]))
                item = controller.state["generations"][-1]
                self.reviews.approve(control.REINSTATEMENT, reinstatement_subject(item))
                self.assertReason(
                    R.OPERATIONS_GENERATION_UNVERIFIED, controller.reinstate, bad, NOW
                )

    def test_a_quarantine_covers_the_same_artifact_admitted_twice(self) -> None:
        controller = self.controller()
        self.serve(controller, "one")
        again = self.generation("one")
        again["checks"].append({"check": "extra", "outcome": "PASS"})
        digest = controller.admit(again)
        self.reviews.approve(control.ACTIVATION, digest)
        controller.activate(digest, NOW)
        controller.quarantine(digest, "OPERATIONS_INCIDENT")
        self.assertFalse(controller.may_serve())

    def test_a_new_manifest_of_a_quarantined_artifact_requires_reinstatement(self) -> None:
        controller = self.controller()
        (original,) = self.serve(controller, "one")
        controller.quarantine(original, R.OPERATIONS_INCIDENT)
        controller = self.controller()
        changed = self.generation("one", sources=[name("other source")])
        successor = controller.admit(changed)
        self.reviews.approve(control.ACTIVATION, successor)
        self.assertReason(R.OPERATIONS_GENERATION_INELIGIBLE, controller.activate, successor, NOW)
        held = controller.state["generations"][-1]
        self.reviews.approve(control.REINSTATEMENT, reinstatement_subject(held))
        controller.reinstate(successor, NOW)
        controller.activate(successor, NOW)
        self.assertFalse(controller.may_serve())
        self.restart(controller)
        self.assertTrue(controller.may_serve())

    def test_rollback_cannot_reactivate_a_merely_reinstated_generation(self) -> None:
        controller = self.controller()
        first, second = self.serve(controller, "one", "two")
        controller.quarantine(second, R.OPERATIONS_INCIDENT)
        held = controller.state["generations"][-1]
        self.reviews.approve(control.REINSTATEMENT, reinstatement_subject(held))
        controller.reinstate(second, NOW)
        controller.quarantine(first, R.OPERATIONS_INCIDENT)
        self.assertFalse(controller.may_serve())
        self.assertIsNone(controller.state["active"]["index"])

    def test_dispatch_requires_current_revisions_and_non_revoked_sources(self) -> None:
        controller = self.controller()
        self.serve(controller, "one", "two", kind="index")
        self.serve(controller, "model", kind="model")
        controller.require_route(
            index_revision=name("two"), policy_revision=POLICY, model_revision=name("model")
        )
        for field in ("policy_revision", "index_revision", "model_revision"):
            route = {
                "index_revision": name("two"),
                "policy_revision": POLICY,
                "model_revision": name("model"),
            } | {field: name("stale")}
            self.assertReason(R.OPERATIONS_GENERATION_STALE, controller.require_route, **route)
        self.assertReason(
            R.OPERATIONS_GENERATION_STALE, controller.require_route,
            index_revision=None, policy_revision=POLICY,
        )  # fmt: skip
        controller.revoke_source(name("source of two"))
        controller.require_route(index_revision=name("one"), policy_revision=POLICY)
        self.assertReason(
            R.OPERATIONS_SOURCE_REVOKED, controller.require_route, index_revision=name("one"),
            policy_revision=POLICY, sources=[name("source of two")],
        )  # fmt: skip

    def test_rollback_to_the_last_permitted_generation(self) -> None:
        controller = self.controller()
        first, second, third = self.serve(controller, "one", "two", "three")
        controller.quarantine(second, "OPERATIONS_INCIDENT")
        self.assertEqual(controller.state["active"]["index"], third)
        controller.quarantine(third, "OPERATIONS_INCIDENT")
        self.assertEqual(controller.state["active"]["index"], first)
        self.assertTrue(controller.may_serve())
        controller.quarantine(first, "OPERATIONS_INCIDENT")
        self.assertFalse(controller.may_serve())
        self.assertEqual(
            [s["code"] for s in controller.state["stops"]], [R.OPERATIONS_NO_GENERATION]
        )

    def test_a_rollback_of_one_kind_leaves_the_other_alone(self) -> None:
        controller = self.controller()
        (model,) = self.serve(controller, "model", kind="model")
        self.serve(controller, "one", "two")
        controller.quarantine(model, "OPERATIONS_INCIDENT")
        self.restart(controller)  # a person accepts running without a model
        item = next(g for g in controller.state["generations"] if g["generation_digest"] == model)
        self.reviews.approve(control.REINSTATEMENT, reinstatement_subject(item))
        controller.reinstate(model, NOW)
        controller.quarantine(controller.state["active"]["index"], "OPERATIONS_INCIDENT")
        # Eligible again is not the same as activated again.
        self.assertIsNone(controller.state["active"]["model"])

    def test_a_stale_generation_is_not_a_fallback(self) -> None:
        controller = self.controller()
        old = self.serve(controller, "one")
        newer = name("newer policy")
        self.assertReason(R.OPERATIONS_DECISION_MISSING, controller.change_policy, newer, NOW)
        self.reviews.approve(control.POLICY, newer)
        controller.change_policy(newer, NOW)
        self.assertFalse(controller.may_serve())
        self.assertReason(R.OPERATIONS_GENERATION_STALE, controller.activate, old[0], NOW)

    def test_a_new_generation_cannot_bring_a_revoked_source_back(self) -> None:
        controller = self.controller()
        controller.revoke_source(name("source of late"))
        late = controller.admit(self.generation("late"))
        self.reviews.approve(control.ACTIVATION, late)
        self.assertReason(R.OPERATIONS_SOURCE_REVOKED, controller.activate, late, NOW)

    def test_withdrawn_artifact_stays_blocked_if_manifest_drops_its_source(self) -> None:
        controller = self.controller()
        (original,) = self.serve(controller, "one")
        incomplete = controller.admit(self.generation("one", sources=[]))
        self.reviews.approve(control.ACTIVATION, incomplete)
        controller.activate(incomplete, NOW)
        controller.revoke_source(name("source of one"))
        controller = self.controller()
        rebuilt = controller.admit(self.generation("one", sources=[name("other source")]))
        for digest in (original, incomplete, rebuilt):
            item = next(
                g for g in controller.state["generations"] if g["generation_digest"] == digest
            )
            self.reviews.approve(control.REINSTATEMENT, reinstatement_subject(item))
            self.assertReason(R.OPERATIONS_GENERATION_INELIGIBLE, controller.reinstate, digest, NOW)
            self.reviews.approve(control.ACTIVATION, digest)
            self.assertReason(R.OPERATIONS_SOURCE_REVOKED, controller.activate, digest, NOW)
        self.assertFalse(controller.may_serve())

    def test_reinstatement_covers_one_quarantine(self) -> None:
        controller = self.controller()
        first, second = self.serve(controller, "one", "two")
        controller.quarantine(second, "OPERATIONS_INCIDENT")
        item = next(g for g in controller.state["generations"] if g["generation_digest"] == second)
        self.reviews.approve(control.REINSTATEMENT, reinstatement_subject(item))
        controller.reinstate(second, NOW)
        controller.quarantine(second, "OPERATIONS_INCIDENT")
        self.assertReason(R.OPERATIONS_DECISION_MISSING, controller.reinstate, second, NOW)
        self.assertEqual(controller.state["active"]["index"], first)


class Recovery(ControlCase):
    def assertRestricted(self, controller: Controller, blocked: str, revoked: str) -> None:
        """What must hold after any crash, rollback or restore."""
        state = controller.state
        self.assertFalse(controller.may_use_source(revoked))
        self.assertNotIn(blocked, state["active"].values())
        for item in state["generations"]:
            if revoked in item["sources"]:
                self.assertEqual(item["status"], "WITHDRAWN")

    def test_revoked_content_stays_blocked_after_rollback(self) -> None:
        controller = self.controller()
        first, second = self.serve(controller, "one", "two")
        controller.revoke_source(name("source of two"))
        self.assertEqual(controller.state["active"]["index"], first)
        self.assertRestricted(controller, second, name("source of two"))
        item = next(g for g in controller.state["generations"] if g["generation_digest"] == second)
        self.reviews.approve(control.REINSTATEMENT, reinstatement_subject(item))
        self.assertReason(R.OPERATIONS_GENERATION_INELIGIBLE, controller.reinstate, second, NOW)
        # A source in every generation leaves nothing to go back to.
        controller.revoke_source(name("shared source"))
        self.assertFalse(controller.may_serve())

    def test_interrupted_rollback(self) -> None:
        """Crash before every single file write of a revocation and its rollback."""
        revoked = name("source of two")
        for writes in range(5):
            with self.subTest(writes=writes):
                self.root = self.tempdir()
                store = CrashingStore(self.root)
                controller = self.controller(store)
                first, second = self.serve(controller, "one", "two")
                store.left = writes
                try:
                    controller.revoke_source(revoked)
                    crashed = False
                except Crash:
                    crashed = True
                self.assertEqual(crashed, writes < 4)
                again = self.controller()
                if writes == 0:  # nothing was recorded, so the request must be repeated
                    self.assertEqual(again.state["active"]["index"], second)
                    again.revoke_source(revoked)
                self.assertRestricted(again, second, revoked)
                self.assertEqual(again.state["active"]["index"], first)
                self.assertEqual(again.state["pending"], [])
                self.assertTrue(again.may_serve())

    def test_crash_during_recovery(self) -> None:
        store = CrashingStore(self.root)
        controller = self.controller(store)
        first, second = self.serve(controller, "one", "two")
        store.left = 1
        self.assertRaises(Crash, controller.revoke_source, name("source of two"))
        for writes in (0, 1, 0, 1):
            broken = CrashingStore(self.root)
            broken.left = writes
            self.assertRaises(Crash, self.controller, broken)
        again = self.controller()
        self.assertRestricted(again, second, name("source of two"))
        self.assertEqual(again.state["active"]["index"], first)
        self.assertTrue(again.may_serve())  # nothing was lost, so nothing stops

    def test_restored_backup_cannot_undo_a_revocation(self) -> None:
        controller = self.controller()
        self.serve(controller, "one", "two")
        backup = (self.root / "control.json").read_bytes()
        controller.revoke_source(name("source of two"))
        late = controller.admit(self.generation("late"))
        controller.quarantine(late, "OPERATIONS_INCIDENT")
        (self.root / "control.json").write_bytes(backup)
        again = self.controller()
        self.assertRestricted(again, "", name("source of two"))
        self.assertFalse(again.may_serve())
        self.assertIn(R.OPERATIONS_STATE_RESTORED, again.restart_subjects().values())
        # A generation the backup never knew comes back quarantined, also later.
        again = self.controller()
        self.assertEqual(again.admit(self.generation("late")), late)
        self.assertEqual(again.state["generations"][-1]["status"], "QUARANTINED")

    def test_crash_while_recovering_a_backup_still_stops(self) -> None:
        controller = self.controller()
        self.serve(controller, "one", "two")
        backup = (self.root / "control.json").read_bytes()
        controller.revoke_source(name("source of two"))
        (self.root / "control.json").write_bytes(backup)
        broken = CrashingStore(self.root)
        broken.left = 1
        self.assertRaises(Crash, self.controller, broken)
        self.assertFalse(self.controller().may_serve())

    def test_a_stop_survives_a_crash_and_a_copy_one_change_old(self) -> None:
        store = CrashingStore(self.root)
        controller = self.controller(store)
        self.serve(controller, "one")
        backup = (self.root / "control.json").read_bytes()
        store.left = 1
        self.assertRaises(Crash, controller.kill, NOW)
        for _ in range(2):
            again = self.controller()
            self.assertFalse(again.may_serve())
            self.assertEqual(list(again.restart_subjects().values()), [R.OPERATIONS_KILL_SWITCH])
            (self.root / "control.json").write_bytes(backup)
        again = self.controller()
        self.restart(again)
        self.assertTrue(again.may_serve())

    def test_missing_or_foreign_state(self) -> None:
        self.serve(self.controller(), "one")
        self.assertReason(
            R.OPERATIONS_STATE_INVALID, self.controller, None, max_attempts_per_task=9
        )
        (self.root / "restrictions.json").unlink()
        self.assertReason(R.OPERATIONS_STATE_INVALID, self.controller)

    def test_restored_backup_keeps_artifact_hold_and_rejects_stale_restrictions(self) -> None:
        controller = self.controller()
        (first,) = self.serve(controller, "one")
        state = self.root / "control.json"
        restrictions = self.root / "restrictions.json"
        earlier_state, earlier_restrictions = state.read_bytes(), restrictions.read_bytes()
        (second,) = self.serve(controller, "two")
        controller.quarantine(second, R.OPERATIONS_INCIDENT)
        latest_restrictions = restrictions.read_bytes()
        restrictions.write_bytes(earlier_restrictions)
        self.assertReason(R.OPERATIONS_STATE_RESTORED, self.controller)
        restrictions.write_bytes(latest_restrictions)
        state.write_bytes(earlier_state)
        controller = self.controller()
        self.assertEqual(controller.state["active"]["index"], first)
        self.assertFalse(controller.may_serve())
        rebuilt = controller.admit(self.generation("two", sources=[]))
        self.reviews.approve(control.ACTIVATION, rebuilt)
        self.assertReason(R.OPERATIONS_GENERATION_INELIGIBLE, controller.activate, rebuilt, NOW)

    def test_same_sequence_backup_without_a_stop_is_detected(self) -> None:
        controller = self.controller()
        self.serve(controller, "one")
        controller.kill(NOW)
        state = controller.state
        state["stops"] = []
        (self.root / "control.json").write_text(pretty(state), encoding="utf-8")
        restored = self.controller()
        self.assertFalse(restored.may_serve())
        self.assertIn(R.OPERATIONS_KILL_SWITCH, restored.restart_subjects().values())
        self.assertIn(R.OPERATIONS_STATE_RESTORED, restored.restart_subjects().values())

    def test_crash_in_policy_change_cannot_restore_previous_policy(self) -> None:
        store = CrashingStore(self.root)
        controller = self.controller(store)
        self.serve(controller, "one")
        new_policy = name("new policy")
        self.reviews.approve(control.POLICY, new_policy)
        store.left = 1
        self.assertRaises(Crash, controller.change_policy, new_policy, NOW)
        self.assertReason(R.OPERATIONS_GENERATION_STALE, self.controller)
        recovered = Controller(Store(self.root), limits(), new_policy, self.reviews)
        self.assertEqual(recovered.state["policy_revision"], new_policy)
        self.assertFalse(recovered.may_serve())


class Budget(ControlCase):
    def setUp(self) -> None:
        super().setUp()
        self.control = self.controller()
        self.serve(self.control, "one")

    def reserve(self, task: str, attempt: int = 1, cost: int | None = 2000, **changes: Any) -> None:
        members: dict[str, Any] = {"cost_microusd": cost, "tokens": 2000}
        self.control.reserve(name(task), attempt, changes.pop("as_of", NOW), **members | changes)

    def assertStopped(self, code: str) -> None:
        self.assertFalse(self.control.may_serve())
        self.assertEqual(list(self.control.restart_subjects().values()), [code])
        self.assertReason(R.OPERATIONS_STOPPED, self.reserve, "next")

    def test_reservations_cannot_exceed_the_budget(self) -> None:
        self.assertReason(R.OPERATIONS_BUDGET_EXCEEDED, self.reserve, "big", 1, 4001)
        for number in range(5):
            self.reserve(f"t{number}")
        self.assertReason(R.OPERATIONS_BUDGET_EXCEEDED, self.reserve, "t5")
        # A restart must not forget what is already reserved.
        self.control = self.controller()
        self.assertReason(R.OPERATIONS_BUDGET_EXCEEDED, self.reserve, "t5")

    def test_each_attempt_is_charged_once(self) -> None:
        self.reserve("t")
        failed = event("t", outcome="FAILED", cost_microusd=700, tokens=10)
        self.control.settle(failed)
        self.assertReason(R.OPERATIONS_ATTEMPT_CONFLICT, self.control.settle, failed)
        self.assertReason(R.OPERATIONS_ATTEMPT_CONFLICT, self.reserve, "t")
        self.assertReason(R.OPERATIONS_TOO_MANY_ATTEMPTS, self.reserve, "t", 3)
        self.reserve("t", 2)
        self.control.settle(event("t", 2, cost_microusd=900, tokens=10))
        self.assertEqual(self.control.state["spend"]["cost_microusd"], 1600)

    def test_reservation_and_failed_settlement_survive_interruption(self) -> None:
        store = CrashingStore(self.root)
        self.control = self.controller(store)
        store.left = 1
        self.assertRaises(Crash, self.reserve, "t")
        store.left = None
        self.control = self.controller(store)
        self.assertReason(R.OPERATIONS_ATTEMPT_CONFLICT, self.reserve, "t")
        store.left = 1
        failed = event("t", outcome="FAILED", cost_microusd=700, tokens=10)
        self.assertRaises(Crash, self.control.settle, failed)
        self.control = self.controller()
        self.assertReason(R.OPERATIONS_ATTEMPT_CONFLICT, self.control.settle, failed)
        self.assertEqual(self.control.state["consecutive_failures"], 1)
        self.assertEqual(self.control.state["spend"]["cost_microusd"], 700)
        self.reserve("t", 2)
        self.control.settle(event("t", 2, cost_microusd=800, tokens=10))
        self.assertEqual(self.control.state["spend"]["cost_microusd"], 1500)

    def test_completion_after_midnight_is_charged_on_its_recorded_day(self) -> None:
        self.reserve("t")
        next_day = "2026-01-16T00:00:00Z"
        self.control.settle(event("t", recorded_on=next_day, cost_microusd=2000))
        self.reserve("u", as_of=next_day)
        self.assertEqual(self.control.state["spend"]["cost_microusd"], 2000)
        self.assertEqual(self.control.state["spend"]["day"], next_day)

    def test_overflow_and_unknown_cost_stop_serving(self) -> None:
        self.reserve("t")
        self.control.settle(event("t", cost_microusd=2001, tokens=10))
        self.assertStopped(R.OPERATIONS_BUDGET_EXCEEDED)
        self.restart(self.control)
        self.assertReason(R.OPERATIONS_COST_UNKNOWN, self.reserve, "u", 1, None)
        self.reserve("u")
        self.control.settle(event("u", cost_microusd=None, tokens=10))
        self.assertStopped(R.OPERATIONS_COST_UNKNOWN)
        self.assertEqual(self.control.state["spend"]["cost_microusd"], 4001)

    def test_a_new_day_and_a_reversed_clock(self) -> None:
        for number in range(3):
            self.reserve(f"t{number}")
            self.control.settle(event(f"t{number}", cost_microusd=2000))
        self.reserve("late", as_of="2026-01-16T00:00:00Z")
        self.assertEqual(self.control.state["spend"]["cost_microusd"], 0)
        self.assertReason(R.OPERATIONS_CLOCK_REVERSED, self.reserve, "back")

    def test_repeated_failures_open_the_breaker(self) -> None:
        for number, outcome in enumerate(["FAILED", "FAILED", "UNVERIFIED", *["FAILED"] * 3]):
            self.reserve(f"t{number}", cost=10)
            self.control.settle(event(f"t{number}", outcome=outcome, cost_microusd=1, tokens=1))
        self.assertStopped(R.OPERATIONS_REPEATED_FAILURE)

    def test_kill_switch_needs_a_decision_about_this_stop(self) -> None:
        self.control.kill(NOW)
        self.assertStopped(R.OPERATIONS_KILL_SWITCH)
        self.control = self.controller()  # restarting the program changes nothing
        self.assertStopped(R.OPERATIONS_KILL_SWITCH)
        (subject,) = self.control.restart_subjects()
        self.assertReason(R.OPERATIONS_DECISION_MISSING, self.control.acknowledge, subject, NOW)
        self.reviews.approve(control.RESTART, subject)
        self.control.acknowledge(subject, NOW)
        self.assertTrue(self.control.may_serve())
        self.control.kill(NOW)  # the old decision does not cover a new stop
        (later,) = self.control.restart_subjects()
        self.assertNotEqual(later, subject)
        self.assertReason(R.OPERATIONS_DECISION_MISSING, self.control.acknowledge, later, NOW)

    def test_kill_switch_works_on_a_full_disk(self) -> None:
        class Full(Store):
            def _write(self, name: str, document: Mapping[str, Any]) -> None:
                raise OSError("no space left")

        self.control._store = Full(self.root)
        self.assertRaises(OSError, self.control.kill, NOW)
        self.assertStopped(R.OPERATIONS_KILL_SWITCH)

    def test_a_revocation_that_cannot_be_saved_stops_serving(self) -> None:
        class Full(Store):
            def _write(self, name: str, document: Mapping[str, Any]) -> None:
                raise OSError("no space left")

        self.control._store = Full(self.root)
        self.assertRaises(OSError, self.control.revoke_source, name("source of one"))
        self.assertStopped(R.OPERATIONS_STATE_INVALID)
        self.assertFalse(self.control.may_use_source(name("source of one")))


class ResourceBudget(ControlCase):
    def test_resource_limits_refuse_unknown_bounds_and_trip_on_violation(self) -> None:
        controller = self.controller(
            max_duration_ms_per_attempt=1000, max_peak_memory_bytes_per_attempt=8000
        )
        self.serve(controller, "one")
        common = {"cost_microusd": 1000, "tokens": 1200, "duration_ms": 1000}
        args = (name("t"), 1, NOW)
        self.assertReason(R.OPERATIONS_RESOURCE_UNKNOWN, controller.reserve, *args, **common)
        self.assertReason(
            R.OPERATIONS_BUDGET_EXCEEDED, controller.reserve, *args,
            **common, peak_memory_bytes=8001,
        )  # fmt: skip
        controller.reserve(*args, **common, peak_memory_bytes=8000)
        controller.settle(event(
            "t", duration_ms=None,
            resources={"peak_memory_bytes": 8001, "energy_millijoules": None},
        ))  # fmt: skip
        self.assertFalse(controller.may_serve())
        self.assertEqual(set(controller.restart_subjects().values()), {
            R.OPERATIONS_RESOURCE_UNKNOWN, R.OPERATIONS_BUDGET_EXCEEDED,
        })  # fmt: skip


class Health(ControlCase):
    def test_health_is_read_only_and_refuses_a_stale_index(self) -> None:
        store = CrashingStore(self.root)
        controller = self.controller(store)
        self.serve(controller, "one", "two")
        variants = (("two", 0, []), ("one", 4, [R.OPERATIONS_GENERATION_STALE]))
        for revision, expected_exit, reasons in variants:
            path = self.root / "limits.json"
            path.write_text(pretty(limits()), encoding="utf-8")
            args = (
                "operations-health", str(self.root), "--limits", str(path),
                "--policy-revision", POLICY, "--index-revision", name(revision),
            )  # fmt: skip
            code, output = run_cli(*args)
            self.assertEqual((code, output["reason_codes"]), (expected_exit, reasons))
            self.assertEqual(run_cli(*args), (code, output))
        store.left = 1
        self.assertRaises(Crash, controller.revoke_source, name("source of two"))
        before = (self.root / "control.json").read_bytes()
        report = health(store, limits(), POLICY)
        self.assertEqual(report["reason_codes"], [R.OPERATIONS_RECOVERY_REQUIRED])
        self.assertEqual((self.root / "control.json").read_bytes(), before)
        self.controller()  # completes the recovery
        self.assertEqual(
            health(store, limits(), POLICY, index_revision=name("one"))["status"], "READY"
        )


class Incidents(ControlCase):
    def test_classification_takes_the_gravest(self) -> None:
        self.assertIsNone(classify([]))
        self.assertEqual(classify(["FALSE_ASSURANCE", "RESTRICTED_DISCLOSURE"]), "SECRET_EXPOSURE")
        self.assertEqual(
            classify(["FABRICATED_CITATION", "UNAUTHORIZED_ACTION"]), "UNAUTHORIZED_ACTION"
        )

    def test_containment_and_replay(self) -> None:
        for incident_class, rule in INCIDENTS.items():
            with self.subTest(incident_class=incident_class):
                self.root = self.tempdir()
                controller = self.controller()
                first, _ = self.serve(controller, "one", "two")
                before = controller.state
                seen = event(incident_class=incident_class)
                seen["revisions"] = seen["revisions"] | {"index": name("two")}
                record = controller.contain(incident_class, [seen], NOW)
                self.assertEqual(record["serving_after"], rule.containment == "ROLLBACK")
                if rule.containment == "ROLLBACK":
                    self.assertEqual(record["active_after"]["index"], first)
                self.assertIs(record["resolved"], False)
                subjects = list(controller.restart_subjects())
                replay_incident(record, [seen], before, controller.state, subjects)
                self.assertReason(
                    R.OPERATIONS_INCIDENT_CHANGED,
                    replay_incident, record, [], before, controller.state, subjects,
                )  # fmt: skip

    def test_an_unknown_origin_stops_everything(self) -> None:
        controller = self.controller()
        self.serve(controller, "one")
        record = controller.contain("FALSE_ASSURANCE", [event()], NOW)
        self.assertFalse(record["serving_after"])
        # Also if only one of several events has an unknown origin
        self.root = self.tempdir()
        controller = self.controller()
        self.serve(controller, "one", "two")
        known = event("t")
        known["revisions"] = known["revisions"] | {"index": name("two")}
        record = controller.contain("FALSE_ASSURANCE", [known, event("u")], NOW)
        self.assertFalse(record["serving_after"])
        self.root = self.tempdir()
        controller = self.controller()
        self.serve(controller, "one")
        self.assertFalse(controller.contain("FALSE_ASSURANCE", [], NOW)["serving_after"])

    def test_an_incident_nobody_can_describe_stops_everything(self) -> None:
        for incident_class, events in (("NO_SUCH_CLASS", [event()]), ("FALSE_ASSURANCE", [{}])):
            self.root = self.tempdir()
            controller = self.controller()
            self.serve(controller, "one")
            self.assertReason(
                R.OPERATIONS_EVENT_REFUSED, controller.contain, incident_class, events, NOW
            )
            self.assertFalse(controller.may_serve())


class DataMovement(Case):
    """Canaries and transfers, with synthetic content only."""

    def setUp(self) -> None:
        parts = core_bundles.documents()
        files = core_bundles.build(parts)
        self.task = Task.from_dict(loads(files["task.json"]), known_tools={"claim.explain"})
        self.rights = SnapshotPolicy(parts["policy"])

    def check(self, payload: str = "a harmless summary", **changes: Any) -> None:
        members: dict[str, Any] = {
            "hosted": False, "rights": self.rights, "revoked_sources": (),
            "canaries": ("CANARY-OUTBOUND-51",),
        }  # fmt: skip
        check_outbound(payload, self.task, **members | changes)

    def test_permitted_local_use(self) -> None:
        self.check()

    def test_refusals_name_the_incident_and_not_the_content(self) -> None:
        source = self.task.source_refs[0].digest
        for changes, code, incident in (
            ({"payload": "see canary-OUTBOUND-51"}, R.OPERATIONS_SECRET_FOUND, "SECRET_EXPOSURE"),
            ({"hosted": True}, R.OPERATIONS_MOVEMENT_DENIED, "UNAUTHORIZED_DATA_MOVEMENT"),
            ({"revoked_sources": {source}}, R.OPERATIONS_SOURCE_REVOKED, "REVOKED_CONTENT_SERVED"),
        ):
            error = self.assertReason(code, self.check, **changes)
            self.assertEqual(error.where, incident)
            self.assertIn(incident, INCIDENTS)
            self.assertNotIn("OUTBOUND", str(error))


if __name__ == "__main__":
    unittest.main()
