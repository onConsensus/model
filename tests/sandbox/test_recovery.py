"""Private-state and source-snapshot regression tests using synthetic bytes."""

from __future__ import annotations

import multiprocessing
import os
import sys
import unittest
from unittest.mock import patch

from oc.core.canonical import digest_bytes, pretty
from oc.core.errors import OcError
from oc.sandbox.jobs import Job, store_artifact
from oc.sandbox.journal import JobJournal
from oc.sandbox.reasons import SandboxReason as R
from oc.sandbox.workers import Ended, NamespaceBackend
from sandbox.test_jobs import FakeBackend, JobCase


class PrivateState(JobCase):
    def test_artifact_writes_detect_preexisting_corruption(self) -> None:
        blob = b"invented artifact"
        digest = digest_bytes(blob)
        target = self.layout.artifacts / digest.removeprefix("sha256:")
        target.write_bytes(b"synthetic corruption")
        self.assertReason("SANDBOX_ARTIFACT_INVALID", store_artifact, self.layout.artifacts, blob)
        self.assertEqual(target.read_bytes(), b"synthetic corruption")
        self.assertEqual(list(self.layout.artifacts.iterdir()), [target])

    def test_unverified_teardown_discards_streams_and_artifacts(self) -> None:
        before = set(self.layout.state.iterdir())
        report = self.run_job(
            self.job(),
            FakeBackend(torn_down=False, stdout=b"synthetic private output", stderr=b"x"),
        )
        self.assertEqual(report["status"], "REJECTED")
        self.assertIn("SANDBOX_CLEANUP_FAILED", report["reason_codes"])
        self.assertFalse(report["cleanup"]["processes_gone"])
        self.assertIsNone(report["stdout_digest"])
        self.assertIsNone(report["stderr_digest"])
        self.assertNotIn("synthetic private output", pretty(report))
        self.assertEqual(set(self.layout.state.iterdir()), before)
        self.assertFalse(list(self.layout.artifacts.iterdir()))

    def test_capture_limit_is_distinct_from_command_failure(self) -> None:
        report = self.run_job(self.job(), FakeBackend(ended=Ended.OUTPUT_LIMIT, exit_code=None))
        self.assertEqual(report["reason_codes"], ["SANDBOX_OUTPUT_LIMIT"])
        self.assertIsNone(report["stdout_digest"])
        self.assertEqual(report["artifacts"], [])

    def test_pre_dispatch_refusal_is_distinct_from_interruption(self) -> None:
        job = Job.from_dict(self.job())
        journal = JobJournal(self.layout.state)

        def refuse() -> dict:
            raise OcError(R.SANDBOX_ISOLATION_UNAVAILABLE, "synthetic path detail")

        self.assertReason("SANDBOX_ISOLATION_UNAVAILABLE", journal.execute, job, refuse)
        record = journal.status(job.job_id)
        self.assertEqual((record["status"], record["receipt"]), ("REFUSED", None))
        self.assertEqual(record["reason_code"], "SANDBOX_ISOLATION_UNAVAILABLE")
        self.assertNotIn("synthetic path detail", pretty(record))
        self.assertReason("SANDBOX_JOB_STATE", journal.execute, job, refuse)

    @unittest.skipUnless(sys.platform == "linux", "the journal recovery test uses fork")
    def test_controller_death_releases_lock_without_resurrecting_job(self) -> None:
        job = Job.from_dict(self.job())
        journal = JobJournal(self.layout.state)
        context = multiprocessing.get_context("fork")
        entered = context.Event()

        def run() -> None:
            def hold() -> dict:
                entered.set()
                os.read(reader, 1)
                raise RuntimeError("interrupted synthetic controller")

            journal.execute(job, hold)

        reader, writer = os.pipe()
        child = context.Process(target=run)
        try:
            child.start()
            self.assertTrue(entered.wait(5))
            self.assertEqual(journal.status(job.job_id)["status"], "RUNNING")
        finally:
            if child.pid is not None:
                child.terminate()
                child.join(5)
                if child.is_alive():
                    child.kill()
                    child.join(5)
            os.close(reader)
            os.close(writer)
        self.assertFalse(child.is_alive())
        self.assertEqual(journal.status(job.job_id)["status"], "INTERRUPTED")
        self.assertReason("SANDBOX_JOB_STATE", journal.execute, job, dict)
        changed = self.job(job_id="synthetic-recovery")
        fresh = Job.from_dict(changed)
        receipt = journal.execute(fresh, lambda: self.run_job(changed, FakeBackend()))
        self.assertEqual(receipt["status"], "COMPLETED")


class StagedInput(JobCase):
    def test_runtime_directory_overlap_refuses_before_native_setup(self) -> None:
        with patch("oc.sandbox.workers._runtime", return_value=([str(self.layout.state)], {})):
            self.assertReason(
                "SANDBOX_ISOLATION_UNAVAILABLE",
                self.run_job,
                self.job(),
                NamespaceBackend(),
            )
