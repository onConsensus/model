"""Regression coverage using benign synthetic directory and policy fixtures."""

from __future__ import annotations

import io
import tarfile
import threading
from pathlib import Path
from typing import Any

from oc.core.canonical import digest_bytes, load_file
from oc.core.contracts import Task
from oc.core.offline import SnapshotPolicy
from oc.sandbox.archives import ArchiveLimits, read_archive
from oc.sandbox.authority import TaskAuthority
from oc.sandbox.boundary import tree_digest
from oc.sandbox.cli import DEFAULT_POLICY
from oc.sandbox.commands import Origin
from oc.sandbox.jobs import Job, ReviewerView, run_job
from oc.sandbox.journal import JobJournal
from oc.sandbox.proposals import build_proposal
from oc_testing import Case, read_tree, write_tree
from sandbox import fixtures
from sandbox.test_boundary import make_zip
from sandbox.test_jobs import DIGEST, T0, T1, FakeBackend, JobCase


class ArchiveAndProposal(Case):
    def test_xz_input_is_preserved_and_truncated_stream_is_refused(self) -> None:
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w:xz") as archive:
            text = b"invented sample"
            entry = tarfile.TarInfo("note.txt")
            entry.size = len(text)
            archive.addfile(entry, io.BytesIO(text))
        data = stream.getvalue()
        self.assertEqual(read_archive(data), {"note.txt": text})
        self.assertReason("SANDBOX_ARCHIVE_INVALID", read_archive, data[:-7])
        self.assertReason(
            "SANDBOX_ARCHIVE_LIMIT",
            read_archive,
            data,
            ArchiveLimits(max_total_bytes=1024, max_container_overhead=1024),
        )

    def test_archive_file_and_folder_names_must_not_collide(self) -> None:
        for files in (
            {"folder": b"file", "folder/member": b"other"},
            {"Docs/one": b"a", "docs/two": b"b"},
        ):
            self.assertReason("SANDBOX_ARCHIVE_INVALID", read_archive, make_zip(files))

    def test_oracle_directories_are_protected_recursively(self) -> None:
        root = self.tempdir()
        for path in (
            "methodology/exp/oracle/cases.json",
            "methodology/exp/suite/ORACLES/cases.json",
            "methodology/exp/oracle.json",
        ):
            self.assertReason(
                "SANDBOX_PATH_PROTECTED",
                build_proposal,
                root,
                fixtures.BASE,
                {path: b"{}\n"},
                scope=["methodology"],
            )


class JobBoundaries(JobCase):
    def test_cross_task_proposal_lease_is_refused_before_execution(self) -> None:
        backend = FakeBackend()
        foreign = self.propose(task_digest=digest_bytes(b"another task"))
        self.assertReason("SANDBOX_LEASE_INVALID", self.run_job, foreign, backend)
        self.assertEqual(backend.ran, 0)
        self.assertEqual(
            self.leases.verify(
                foreign["lease"]["token"], writer="writer-1", base_revision=fixtures.BASE, now=T0
            ).task_digest,
            DIGEST,
        )

    def test_prefired_cancellation_starts_no_worker(self) -> None:
        backend, cancelled = FakeBackend(), threading.Event()
        cancelled.set()
        result = self.run_job(self.job(), backend, cancel=cancelled)
        self.assertEqual(
            (result["status"], result["reason_codes"]), ("CANCELLED", ["SANDBOX_CANCELLED"])
        )
        self.assertEqual(backend.ran, 0)
        self.assertTrue(result["cleanup"]["processes_gone"])

    def test_total_captured_output_is_bounded_before_storage(self) -> None:
        backend = FakeBackend(stdout=b"hello", files={"note": b"there"})
        job = self.job(expected_outputs=["note"])
        job["limits"]["output_bytes"] = 9
        result = self.run_job(job, backend)
        self.assertEqual(result["reason_codes"], ["SANDBOX_OUTPUT_LIMIT"])
        self.assertIsNone(result["stdout_digest"])

    def test_read_only_jobs_cannot_reserve_proposal_outputs(self) -> None:
        backend = FakeBackend()
        job = self.job(actor_role="verifier", expected_outputs=["proposed/src/a.txt"])
        self.assertReason("SANDBOX_OUTPUT_UNEXPECTED", self.run_job, job, backend)
        self.assertEqual(backend.ran, 0)

    def test_a_reviewer_gets_an_immutable_receipt_view(self) -> None:
        job = self.job(expected_outputs=["note"])
        receipt = self.run_job(job, FakeBackend(files={"note": b"hello"}))
        view = ReviewerView(self.layout, receipt)
        receipt["artifacts"][0]["path"] = "elsewhere"
        self.assertEqual(view.artifact("note"), b"hello")

    def test_interrupted_job_is_reported_and_requires_a_new_id(self) -> None:
        job = Job.from_dict(self.job())
        journal = JobJournal(self.layout.state)
        self.assertEqual(journal.status(job.job_id)["status"], "NOT_FOUND")
        self.assertFalse((self.layout.state / "jobs").exists())

        def interrupted() -> Any:
            self.assertEqual(journal.status(job.job_id)["status"], "RUNNING")
            raise RuntimeError("invented controller interruption")

        with self.assertRaises(RuntimeError):
            journal.execute(job, interrupted)
        report = journal.status(job.job_id)
        self.assertEqual((report["status"], report["receipt"]), ("INTERRUPTED", None))
        self.assertReason("SANDBOX_JOB_STATE", journal.execute, job, interrupted)
        data = self.job(job_id="fresh-job")
        fresh = Job.from_dict(data)
        receipt = journal.execute(fresh, lambda: self.run_job(data, FakeBackend()))
        self.assertEqual(journal.status(fresh.job_id)["receipt"], receipt)


class AuthorizedSnapshot(JobCase):
    def snapshot(self, *, expires: str = "2099-01-01T00:00:00Z") -> tuple[dict, TaskAuthority]:
        for relative in read_tree(self.layout.source):
            (self.layout.source / relative).unlink()
        write_tree(self.layout.source, fixtures.SOURCE)
        policy = SnapshotPolicy(fixtures.policy_document(expires))
        data = fixtures.task_document(policy)
        task = Task.from_dict(data, known_tools=["sandbox.test"])
        job = load_file(fixtures.ROOT / "job.json") | {"task_digest": task.digest}
        return job, TaskAuthority(task, policy, task.actor_role)

    def run_authorized(
        self, data: dict, authority: TaskAuthority, backend: FakeBackend, **options: Any
    ) -> dict:
        options.setdefault("now", (T0, T0))
        return run_job(
            data,
            layout=self.layout,
            policy=DEFAULT_POLICY,
            backend=backend,
            authority=authority,
            **options,
        )

    def test_fixture_is_reproducible_and_launches_only_from_task(self) -> None:
        self.assertEqual(read_tree(fixtures.ROOT), fixtures.build())
        data, authority = self.snapshot()
        backend = FakeBackend()
        self.assertReason(
            "SANDBOX_DOCUMENT_INSTRUCTIONS",
            self.run_authorized,
            data,
            authority,
            backend,
            origin=Origin.DOCUMENT,
        )
        stale = load_file(fixtures.ROOT / "stale-job.json")
        self.assertReason("SANDBOX_SOURCE_CHANGED", self.run_authorized, stale, authority, backend)
        self.assertEqual(backend.ran, 0)
        first = self.run_authorized(data, authority, backend)
        self.assertEqual((first["status"], backend.ran), ("COMPLETED", 1))
        self.assertEqual(first, self.run_authorized(data, authority, backend))

    def test_worker_reads_verified_copy_and_changed_original_rejects_streams(self) -> None:
        data, authority = self.snapshot()
        worker = FakeBackend(stdout=b"synthetic private output")
        staged = []

        def observe(source: Path) -> None:
            staged.append(source)
            self.assertNotEqual(source, self.layout.source)
            self.assertEqual((source / "notes.md").read_bytes(), fixtures.SOURCE["notes.md"])
            (self.layout.source / "notes.md").write_bytes(b"synthetic concurrent edit")
            self.assertEqual((source / "notes.md").read_bytes(), fixtures.SOURCE["notes.md"])

        worker.during = observe
        receipt = self.run_authorized(data, authority, worker)
        self.assertEqual(receipt["status"], "REJECTED")
        self.assertIn("SANDBOX_SOURCE_CHANGED", receipt["reason_codes"])
        self.assertIsNone(receipt["stdout_digest"])
        self.assertEqual(len(staged), 1)
        self.assertFalse(staged[0].exists())

    def test_task_role_and_tool_budget_are_enforced(self) -> None:
        data, authority = self.snapshot()
        backend = FakeBackend()
        for override in (
            {"actor_role": "operator"},
            {"limits": data["limits"] | {"wall_ms": 10001}},
        ):
            self.assertReason(
                "SANDBOX_TASK_NOT_AUTHORIZED",
                self.run_authorized,
                data | override,
                authority,
                backend,
            )
        for override in (
            {"requested_tools": ["sandbox.propose"]},
            {"budget": authority.task.budget.to_dict() | {"max_tool_calls": 0}},
        ):
            task = Task.from_dict(
                authority.task.to_dict() | override, known_tools=["sandbox.test", "sandbox.propose"]
            )
            changed = TaskAuthority(task, authority.rights, task.actor_role)
            self.assertReason(
                "SANDBOX_TASK_NOT_AUTHORIZED",
                self.run_authorized,
                data | {"task_digest": task.digest},
                changed,
                backend,
            )
        self.assertEqual(backend.ran, 0)

    def test_extra_source_or_checkout_metadata_is_refused(self) -> None:
        data, authority = self.snapshot()
        backend = FakeBackend()
        for path in ("other.txt", ".git"):
            write_tree(self.layout.source, {path: b"unlisted synthetic input"})
            try:
                self.assertReason(
                    "SANDBOX_SOURCE_NOT_AUTHORIZED", self.run_authorized, data, authority, backend
                )
            finally:
                (self.layout.source / path).unlink()
        self.assertEqual(backend.ran, 0)
        self.assertEqual(tree_digest(self.layout.source), data["source_digest"])

    def test_retrieval_rights_do_not_grant_retention(self) -> None:
        data, _ = self.snapshot()
        policy = fixtures.policy_document()
        policy["rules"] = [rule for rule in policy["rules"] if rule["action"] != "store"]
        rights = SnapshotPolicy(policy)
        task = Task.from_dict(fixtures.task_document(rights), known_tools=["sandbox.test"])
        authority = TaskAuthority(task, rights, task.actor_role)
        backend = FakeBackend()
        self.assertReason(
            "SANDBOX_SOURCE_NOT_AUTHORIZED",
            self.run_authorized,
            data | {"task_digest": task.digest},
            authority,
            backend,
        )
        self.assertEqual(backend.ran, 0)

    def test_source_permission_expiry_discards_output_without_reading_it_back(self) -> None:
        data, authority = self.snapshot(expires=T1)
        backend = FakeBackend(stdout=b"synthetic note")
        result = self.run_authorized(data, authority, backend, now=(T0, T1))
        self.assertEqual(
            (result["status"], result["reason_codes"]),
            ("REJECTED", ["SANDBOX_SOURCE_NOT_AUTHORIZED"]),
        )
        self.assertIsNone(result["stdout_digest"])
        self.assertFalse((self.layout.state / digest_bytes(b"synthetic note")[7:]).exists())
