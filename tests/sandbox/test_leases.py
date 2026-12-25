import multiprocessing
import sqlite3
import unittest
from pathlib import Path
from typing import Any

from oc.core.errors import OcError, Reason
from oc.core.schema import validate
from oc.sandbox.leases import Lease, LeaseStore, overlaps
from oc_testing import Case

BASE = "git:" + "a" * 40
REPO = "onConsensus/synthetic"
T0, T1, T2 = "2026-01-01T10:00:00Z", "2026-01-01T11:00:00Z", "2026-01-01T12:00:00Z"


def acquire(store: LeaseStore, **members: Any) -> Lease:
    defaults: dict[str, Any] = {
        "task_id": "task-1",
        "repository": REPO,
        "base_revision": BASE,
        "writer": "writer-1",
        "scope": ["src/a"],
        "now": T0,
        "expires_at": T1,
    }
    return store.acquire(**(defaults | members))


def contend(path: str, name: str, results: Any) -> None:
    try:
        acquire(LeaseStore(Path(path)), writer=name)
        results.put("won")
    except OcError as error:
        results.put(str(error.code))


class Leases(Case):
    def setUp(self) -> None:
        self.path = self.tempdir() / "leases.sqlite"
        self.store = LeaseStore(self.path)

    def test_double_writer(self) -> None:
        first = acquire(self.store)
        validate(first.to_dict(), "v1/sandbox/lease.schema.json")
        for members in (
            {"writer": "writer-2"},
            {},  # the same writer may be two processes
            {"scope": ["src/a/deep/file.py"]},
            {"scope": ["src"]},
            {"scope": ["SRC/A"]},
            {"repository": REPO.upper()},
        ):
            with self.subTest(members=members):
                self.assertReason("SANDBOX_LEASE_HELD", acquire, self.store, **members)
        other = acquire(self.store, writer="writer-2", scope=["src/ab", "docs"])
        self.assertGreater(other.token, first.token)
        acquire(self.store, writer="writer-2", repository="onConsensus/another")

    def test_one_of_many_processes_wins(self) -> None:
        context = multiprocessing.get_context("spawn")
        results = context.Queue()
        workers = [
            context.Process(target=contend, args=(str(self.path), f"writer-{n}", results))
            for n in range(6)
        ]
        for worker in workers:
            worker.start()
        outcomes = sorted(results.get(timeout=60) for _ in workers)
        for worker in workers:
            worker.join()
        self.assertEqual(outcomes, ["SANDBOX_LEASE_HELD"] * 5 + ["won"])

    def test_expiry_recovery_and_stale_writer(self) -> None:
        old = acquire(self.store)
        # The lease ends at its expiry, not after it.
        new = acquire(self.store, writer="writer-2", now=T1, expires_at=T2)
        self.assertGreater(new.token, old.token)
        self.assertEqual([lease.token for lease in self.store.recover(T1)], [old.token])
        as_old = {"writer": "writer-1", "base_revision": BASE, "now": T1}
        for call in (self.store.verify, self.store.release):
            self.assertReason("SANDBOX_LEASE_EXPIRED", call, old.token, **as_old)
        self.assertReason(
            "SANDBOX_LEASE_EXPIRED", self.store.renew, old.token, expires_at=T2, **as_old
        )
        self.store.verify(new.token, writer="writer-2", base_revision=BASE, now=T1)

    def test_expiry_is_kept_when_the_request_is_refused(self) -> None:
        old = acquire(self.store)
        self.assertReason(
            "SANDBOX_LEASE_EXPIRED",
            self.store.verify, old.token, writer="writer-1", base_revision=BASE, now=T1,
        )  # fmt: skip
        self.assertReason("SANDBOX_CLOCK_REVERSED", acquire, self.store, now=T0, scope=["x"])

    def test_clock_cannot_revive_a_lease(self) -> None:
        lease = acquire(self.store)
        self.store.recover(T1)
        self.assertReason(
            "SANDBOX_CLOCK_REVERSED",
            self.store.verify, lease.token, writer="writer-1", base_revision=BASE, now=T0,
        )  # fmt: skip

    def test_renew_and_release(self) -> None:
        lease = acquire(self.store)
        mine: dict[str, Any] = {"writer": "writer-1", "base_revision": BASE, "now": T0}
        self.assertEqual(self.store.renew(lease.token, expires_at=T2, **mine).expires_at, T2)
        self.assertReason(
            "SANDBOX_LEASE_INVALID", self.store.renew, lease.token, expires_at=T1, **mine
        )
        self.assertEqual(self.store.release(lease.token, **mine).state, "released")
        self.assertReason("SANDBOX_LEASE_INVALID", self.store.verify, lease.token, **mine)
        acquire(self.store, writer="writer-2")

    def test_wrong_writer_base_or_token(self) -> None:
        lease = acquire(self.store)
        good: dict[str, Any] = {"writer": "writer-1", "base_revision": BASE, "now": T0}
        for token, change in (
            (lease.token, {"writer": "writer-2"}),
            (lease.token, {"base_revision": "git:" + "b" * 40}),
            (99, {}),
        ):
            self.assertReason("SANDBOX_LEASE_INVALID", self.store.verify, token, **(good | change))

    def test_invalid_requests(self) -> None:
        for members, code in (
            ({"expires_at": T0}, "SANDBOX_LEASE_INVALID"),
            ({"expires_at": "2026-01-02T10:00:00Z"}, "SANDBOX_LEASE_INVALID"),
            ({"base_revision": "main"}, Reason.SCHEMA_INVALID),
            ({"scope": []}, Reason.SCHEMA_INVALID),
            ({"scope": ["../x"]}, Reason.SCHEMA_INVALID),
        ):
            self.assertReason(code, acquire, self.store, **members)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM leases").fetchone()[0], 0)

    def test_scope(self) -> None:
        lease = acquire(self.store)
        self.assertTrue(lease.covers("src/a"))
        self.assertTrue(lease.covers("src/a/b.py"))
        self.assertFalse(lease.covers("src/ab"))
        self.assertFalse(lease.covers("src"))
        self.assertTrue(overlaps(["é"], ["e\u0301"]))


if __name__ == "__main__":
    unittest.main()
