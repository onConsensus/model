"""Conformance of the launcher transport using local, trusted synthetic children."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from oc.sandbox._launcher import STOPPED
from oc.sandbox._supervisor import Ended, Exchange, exchange
from oc.sandbox.workers import Limits, NamespaceBackend
from oc_testing import Case


@unittest.skipUnless(sys.platform == "linux", "the launcher transport serves Linux")
class Supervision(Case):
    def child(self, program: str) -> subprocess.Popen[bytes]:
        return subprocess.Popen(
            [sys.executable, "-I", "-S", "-c", program],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={},
            close_fds=True,
            start_new_session=True,
        )

    def test_synthetic_echo_round_trip(self) -> None:
        request = b"invented launcher input\n"
        with self.child("import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())") as proc:
            captured = exchange(
                proc,
                request,
                threading.Event(),
                deadline=time.monotonic() + 3,
                stdout_limit=1024,
                diagnostics_limit=128,
                shutdown_seconds=1,
            )
        self.assertEqual(
            (captured.ended, captured.returncode, captured.output), (Ended.EXITED, 0, request)
        )

    def test_receiver_never_keeps_bytes_beyond_its_budget(self) -> None:
        with self.child("import sys; sys.stdout.buffer.write(b'x' * 8192)") as proc:
            result = exchange(
                proc,
                b"",
                threading.Event(),
                deadline=time.monotonic() + 3,
                stdout_limit=1024,
                diagnostics_limit=128,
                shutdown_seconds=1,
            )
        self.assertEqual(result.ended, Ended.OUTPUT_LIMIT)
        self.assertLessEqual(len(result.output), 1024)

    def test_timeout_and_cancellation_reap_trusted_transport_child(self) -> None:
        for cancel in (False, True):
            with self.subTest(cancel=cancel):
                token = threading.Event()
                with self.child("import time; time.sleep(30)") as proc:
                    if cancel:
                        token.set()
                    result = exchange(
                        proc,
                        b"",
                        token,
                        deadline=time.monotonic() + 0.1,
                        stdout_limit=1024,
                        diagnostics_limit=128,
                        shutdown_seconds=1,
                    )
                    self.assertIsNotNone(proc.poll())
                self.assertEqual(result.ended, Ended.CANCELLED if cancel else Ended.TIMED_OUT)
                self.assertIn(result.returncode, (-signal.SIGTERM, -signal.SIGKILL))

    def test_launcher_environment_and_inherited_pipes_are_explicit(self) -> None:
        # The child may read its own fixed stdin. The parent's extra pipe is separate.
        reader, writer = os.pipe()
        try:
            os.set_inheritable(writer, True)
            inode = os.fstat(writer).st_ino
            program = (
                f"import os\nprint(sorted(os.environ))\n"
                f"try: print(os.fstat({writer}).st_ino == {inode})\n"
                "except OSError: print(False)\n"
            )
            with self.child(program) as proc:
                captured = exchange(
                    proc,
                    b"",
                    threading.Event(),
                    deadline=time.monotonic() + 3,
                    stdout_limit=1024,
                    diagnostics_limit=128,
                    shutdown_seconds=1,
                )
            env_names, inherited = captured.output.splitlines()
            self.assertIn(env_names, (b"[]", b"['LC_CTYPE']"))
            self.assertEqual(inherited, b"False")
            self.assertEqual(captured.returncode, 0)
        finally:
            os.close(reader)
            os.close(writer)

    def test_frame_shape_and_aggregate_size(self) -> None:
        import json
        import struct

        payload = b"abc" + b"def" + b"ghi"
        wire = json.dumps(
            {
                "exit_code": 0,
                "streams": [3, 3],
                "files": [{"path": "notes.txt", "kind": "file", "size": 3}],
            }
        ).encode()
        frame = struct.pack(">Q", len(wire)) + wire + payload
        self.assertEqual(NamespaceBackend._decode(frame, True, 1, 8).ended, Ended.OUTPUT_LIMIT)
        parsed = NamespaceBackend._decode(frame, True, 1, 9)
        self.assertEqual(
            (parsed.stdout, parsed.stderr, parsed.files), (b"abc", b"def", {"notes.txt": b"ghi"})
        )
        self.assertEqual(NamespaceBackend._decode(frame[:-1], True, 1, 9).ended, Ended.CRASHED)

    def test_only_acknowledged_teardown_counts_for_cancellation(self) -> None:
        backend = NamespaceBackend()
        for code, acknowledged in ((STOPPED, True), (17, False), (None, False)):
            with (
                self.subTest(code=code),
                patch("oc.sandbox.workers.os.geteuid", return_value=1000),
                patch("oc.sandbox.workers._runtime", return_value=([], {})),
                patch("oc.sandbox.workers.subprocess.Popen"),
                patch(
                    "oc.sandbox.workers.supervise",
                    return_value=Exchange(Ended.CANCELLED, bytearray(), bytearray(), code),
                ),
            ):
                result = backend.run(("synthetic",), Path("/"), Limits(), threading.Event())
            self.assertEqual((result.ended, result.torn_down), (Ended.CANCELLED, acknowledged))
