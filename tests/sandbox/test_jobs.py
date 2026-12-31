import subprocess
import sys
import threading
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any

from oc.core.canonical import digest_bytes, loads
from oc.core.errors import OcError, Reason
from oc.sandbox.boundary import Layout, tree_digest
from oc.sandbox.commands import CommandPolicy, CommandSpec
from oc.sandbox.jobs import Job, ReviewerView, check_receipt, read_artifact, run_job, store_artifact
from oc.sandbox.leases import LeaseStore
from oc.sandbox.workers import GUARANTEES, Ended, Limits, WorkerResult
from oc_testing import Case, read_tree, write_tree

BASE = "git:" + "a" * 40
REPO = "onConsensus/synthetic"
DIGEST = digest_bytes(b"synthetic task")
T0, T1, T2 = "2026-01-01T10:00:00Z", "2026-01-01T11:00:00Z", "2026-01-01T12:00:00Z"
SOURCE = {"src/a.txt": b"one\n", "methodology/demo/protocol/v1.json": b"{}\n"}
SCRIPT = CommandSpec("script", (sys.executable, "{file}"), {"file": "path"})
EDIT = CommandSpec("edit", (sys.executable, "{file}"), {"file": "path"}, proposes=True)
POLICY = CommandPolicy([SCRIPT, EDIT])


class FakeBackend:
    """Returns a prepared result. Used for the rules that do not need a real worker."""

    id = "fake"

    def __init__(self, shown: frozenset[str] = GUARANTEES, **result: Any) -> None:
        self.shown = shown
        self.ran = 0
        self.during: Callable[[Path], None] = lambda source: None
        defaults: dict[str, Any] = {
            "ended": Ended.EXITED, "exit_code": 0, "stdout": b"", "stderr": b"", "files": {},
            "special": (), "torn_down": True, "wall_ms": 1,
        }  # fmt: skip
        self.result = WorkerResult(**(defaults | result))

    def probe(self) -> frozenset[str]:
        return self.shown

    def run(
        self, argv: tuple[str, ...], source: Path, limits: Limits, cancel: threading.Event
    ) -> WorkerResult:
        self.ran += 1
        self.during(source)
        return self.result


class JobCase(Case):
    def setUp(self) -> None:
        root = self.tempdir().resolve()
        for name in ("source", "scratch", "artifacts", "state"):
            (root / name).mkdir()
        self.layout = Layout(*(root / n for n in ("source", "scratch", "artifacts", "state")))
        write_tree(self.layout.source, SOURCE)
        self.leases = LeaseStore(self.layout.state / "leases.sqlite")

    def job(self, **changes: Any) -> dict[str, Any]:
        return {
            "schema_version": "1.0",
            "job_id": "synthetic-job",
            "task_digest": DIGEST,
            "as_of": T0,
            "actor_role": "operator",
            "repository": REPO,
            "base_revision": BASE,
            "source_digest": tree_digest(self.layout.source),
            "command": {"id": "script", "parameters": {"file": "src/a.txt"}},
            "expected_outputs": [],
            "protected": [],
            "lease": None,
            "limits": Limits(wall_ms=20_000).to_dict(),
        } | changes

    def propose(self, **changes: Any) -> dict[str, Any]:
        lease = self.leases.acquire(
            task_id="t", repository=REPO, base_revision=BASE, writer="writer-1",
            scope=["src", "methodology"], now=T0, expires_at=T1, task_digest=DIGEST,
        )  # fmt: skip
        return self.job(
            command={"id": "edit", "parameters": {"file": "src/a.txt"}},
            lease={"token": lease.token, "writer": "writer-1"},
            **changes,
        )

    def run_job(self, job: dict[str, Any], backend: Any, **options: Any) -> dict[str, Any]:
        """Run a job and check what must hold for every receipt."""
        before = read_tree(self.layout.source)
        options.setdefault("now", (T0, T0))
        receipt = run_job(
            job, layout=self.layout, policy=POLICY, backend=backend, leases=self.leases, **options
        )
        check_receipt(receipt)
        if receipt["cleanup"]["source_unchanged"]:
            self.assertEqual(read_tree(self.layout.source), before)
        if receipt["status"] != "COMPLETED":
            self.assertEqual(receipt["artifacts"], [])
            self.assertIsNone(receipt["proposal_digest"])
            self.assertEqual(list(self.layout.artifacts.iterdir()), [])
        self.assertEqual(receipt["status"] == "COMPLETED", receipt["reason_codes"] == [])
        return receipt


class Rules(JobCase):
    def assertRejected(self, code: str, backend: FakeBackend, job: Any = None, **opt: Any) -> None:
        receipt = self.run_job(job or self.job(), backend, **opt)
        self.assertEqual((receipt["status"], receipt["reason_codes"]), ("REJECTED", [code]))

    def test_fails_closed_without_isolation(self) -> None:
        for shown in (frozenset(), GUARANTEES - {"no_network"}, GUARANTEES - {"read_only_source"}):
            backend = FakeBackend(frozenset(shown))
            self.assertReason("SANDBOX_ISOLATION_UNAVAILABLE", self.run_job, self.job(), backend)
            self.assertEqual(backend.ran, 0)

    def test_nothing_runs_for_a_refused_job(self) -> None:
        backend = FakeBackend()
        edit = {"id": "edit", "parameters": {"file": "src/a.txt"}}
        for changes, code in (
            ({"command": {"id": "sh", "parameters": {}}}, "SANDBOX_COMMAND_DENIED"),
            ({"command": edit, "actor_role": "verifier"}, "SANDBOX_REVIEWER_READ_ONLY"),
            ({"command": edit}, "SANDBOX_LEASE_INVALID"),
            ({"source_digest": DIGEST}, "SANDBOX_SOURCE_CHANGED"),
            ({"schema_version": "2.0"}, Reason.UNSUPPORTED_VERSION),
            ({"base_revision": "main"}, Reason.SCHEMA_INVALID),
        ):
            with self.subTest(code=code):
                self.assertReason(code, self.run_job, self.job(**changes), backend)
        self.assertEqual(backend.ran, 0)

    def test_declared_outputs(self) -> None:
        job = self.job(expected_outputs=["report.txt"])
        receipt = self.run_job(job, FakeBackend(files={"report.txt": b"ok"}))
        self.assertEqual(receipt["status"], "COMPLETED")
        view = ReviewerView(self.layout, receipt)
        self.assertEqual(view.artifact("report.txt"), b"ok")
        self.assertReason("SANDBOX_ARTIFACT_INVALID", view.artifact, "other")

    def test_undeclared_or_missing_outputs(self) -> None:
        unexpected = "SANDBOX_OUTPUT_UNEXPECTED"
        self.assertRejected(unexpected, FakeBackend(files={"surprise": b"x"}))
        self.assertRejected(unexpected, FakeBackend(files={"proposed/src/a.txt": b"x"}))
        self.assertRejected(unexpected, FakeBackend(files={"a\\b": b"x"}))
        self.assertRejected(unexpected, FakeBackend(special=("link",)))
        self.assertRejected(
            "SANDBOX_OUTPUT_MISSING", FakeBackend(), self.job(expected_outputs=["report.txt"])
        )

    def test_a_changed_source_or_a_survivor_rejects_the_result(self) -> None:
        self.assertRejected("SANDBOX_CLEANUP_FAILED", FakeBackend(torn_down=False))
        self.assertRejected("SANDBOX_WORKER_FAILED", FakeBackend(ended=Ended.CRASHED))
        backend = FakeBackend()
        backend.during = lambda source: write_tree(source, {"src/a.txt": b"changed"})
        self.assertRejected("SANDBOX_SOURCE_CHANGED", backend)

    def test_proposal(self) -> None:
        receipt = self.run_job(self.propose(), FakeBackend(files={"proposed/src/a.txt": b"two\n"}))
        self.assertEqual(receipt["status"], "COMPLETED")
        content = ReviewerView(self.layout, receipt).proposal()
        proposal = loads(content or b"")
        self.assertIn("-one\n+two\n", proposal["diff"])
        self.assertIs(proposal["applied"], False)

    def test_protocol_edit_is_rejected(self) -> None:
        backend = FakeBackend(files={"proposed/methodology/demo/protocol/v1.json": b"[]\n"})
        self.assertRejected("SANDBOX_PATH_PROTECTED", backend, self.propose())

    def test_task_can_protect_more(self) -> None:
        backend = FakeBackend(files={"proposed/src/a.txt": b"two\n"})
        self.assertRejected("SANDBOX_PATH_PROTECTED", backend, self.propose(protected=["src/*"]))

    def test_lease_lost_during_the_run(self) -> None:
        backend = FakeBackend(files={"proposed/src/a.txt": b"two\n"})
        self.assertRejected("SANDBOX_LEASE_EXPIRED", backend, self.propose(), now=(T0, T1))

    def test_receipt_is_deterministic_and_tamper_evident(self) -> None:
        job = self.job()
        first = self.run_job(job, FakeBackend(stdout=b"x", wall_ms=1))
        self.assertEqual(first, self.run_job(job, FakeBackend(stdout=b"x", wall_ms=999)))
        self.assertReason("SANDBOX_ARTIFACT_INVALID", check_receipt, first | {"exit_code": 1})
        self.assertEqual(read_artifact(self.layout.state, first["stdout_digest"]), b"x")

    def test_artifact_store(self) -> None:
        store = self.layout.artifacts
        digest = store_artifact(store, b"data")
        self.assertEqual(store_artifact(store, b"data"), digest)
        path = store / digest.removeprefix("sha256:")
        self.assertEqual([item.name for item in store.iterdir()], [path.name])
        path.write_bytes(b"other")
        self.assertReason("SANDBOX_ARTIFACT_INVALID", read_artifact, store, digest)
        path.unlink()
        self.assertReason("SANDBOX_ARTIFACT_INVALID", read_artifact, store, digest)

    def test_reviewer_view_only_reads(self) -> None:
        public = {name for name in dir(ReviewerView) if not name.startswith("_")}
        self.assertEqual(public, {"artifact", "proposal", "status"})

    def test_job_contract(self) -> None:
        self.assertEqual(Job.from_dict(self.job()).digest, Job.from_dict(self.job()).digest)
        with self.assertRaises(OcError):
            Job.from_dict(self.job(limits=Limits().to_dict() | {"wall_ms": 0}))


class CommandLine(Case):
    def test_probe_reports_honestly(self) -> None:
        from oc_testing import ROOT

        run = subprocess.run(
            [sys.executable, "-m", "oc", "sandbox", "probe"],
            env={"PYTHONPATH": str(ROOT / "src")},
            capture_output=True,
        )
        output = loads(run.stdout)
        self.assertEqual(run.returncode == 0, output["missing"] == [], output)
        self.assertEqual(set(output["shown"]) | set(output["missing"]), GUARANTEES)


if __name__ == "__main__":
    unittest.main()
