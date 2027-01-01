"""Attacks on the real worker. Every program here is a harmless fixture written below.

Without isolation (macOS, root, or a kernel that forbids user namespaces) these
are skipped, and jobs are refused. Set OC_REQUIRE_ISOLATION=1, as CI does, to make
that a failure instead of a skip.
"""

import os
import signal
import socket
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from typing import Any

from oc.core.errors import OcError
from oc.sandbox.workers import Limits, NamespaceBackend, require_isolation
from oc_testing import ROOT, write_tree
from sandbox.test_jobs import JobCase

BACKEND = NamespaceBackend()


def unavailable() -> str | None:
    try:
        require_isolation(BACKEND)
    except OcError as error:
        return error.detail
    return None


def processes_with(marker: str) -> list[int]:
    """Host PIDs whose command line contains `marker`."""
    found = []
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit() and int(entry.name) != os.getpid():
            try:
                if marker.encode() in (entry / "cmdline").read_bytes():
                    found.append(int(entry.name))
            except OSError:
                pass
    return found


class Containment(JobCase):
    def setUp(self) -> None:
        if reason := unavailable():
            if os.environ.get("OC_REQUIRE_ISOLATION") == "1":
                self.fail(f"isolation is required but unavailable: {reason}")
            self.skipTest(f"no isolation here: {reason}")
        super().setUp()

    def script(self, program: str, **options: Any) -> dict[str, Any]:
        write_tree(self.layout.source, {"script.py": program.encode()})
        cancel = options.pop("cancel", None)
        limits = Limits(**({"wall_ms": 20_000} | options.pop("limits", {}))).to_dict()
        command = {"id": "script", "parameters": {"file": "script.py"}}
        job = self.job(command=command, limits=limits, **options)
        receipt = self.run_job(job, BACKEND, cancel=cancel)
        self.assertEqual(
            receipt["cleanup"],
            {"processes_gone": True, "source_unchanged": True, "storage": "memory"},
        )
        return receipt

    def assertCompletes(self, program: str, **options: Any) -> dict[str, Any]:
        receipt = self.script(program, **options)
        if receipt["status"] != "COMPLETED":
            name = (receipt["stderr_digest"] or "").removeprefix("sha256:")
            log = self.layout.state / name
            self.fail(f"{receipt['reason_codes']}: {log.read_text() if name else ''}")
        return receipt

    def test_plain_job_is_deterministic(self) -> None:
        program = "open('/out/r.txt', 'w').write(open('/src/src/a.txt').read())"
        first = self.assertCompletes(program, expected_outputs=["r.txt"])
        self.assertEqual(first, self.assertCompletes(program, expected_outputs=["r.txt"]))

    def test_real_proposal(self) -> None:
        program = (
            "import os\nos.makedirs('/out/proposed/src')\n"
            "open('/out/proposed/src/a.txt', 'w').write('two\\n')\n"
        )
        write_tree(self.layout.source, {"edit.py": program.encode()})
        job = self.propose() | {"command": {"id": "edit", "parameters": {"file": "edit.py"}}}
        receipt = self.run_job(job, BACKEND)
        self.assertEqual(receipt["status"], "COMPLETED")
        self.assertIsNotNone(receipt["proposal_digest"])

    def test_source_is_read_only(self) -> None:
        self.assertCompletes(
            "import os\n"
            "attacks = [lambda: open('/src/src/a.txt', 'w'), lambda: open('/src/new', 'w'),\n"
            "           lambda: os.unlink('/src/src/a.txt'), lambda: os.mkdir('/src/d'),\n"
            "           lambda: os.chmod('/src/script.py', 0o777),\n"
            "           lambda: os.utime('/src/script.py'),\n"
            "           lambda: os.rename('/src/src', '/src/other'), lambda: open('/usr/x', 'w'),\n"
            "           lambda: open('/x', 'w')]\n"
            "for index, attack in enumerate(attacks):\n"
            "    try:\n"
            "        attack()\n"
            "    except OSError:\n"
            "        continue\n"
            "    raise SystemExit(f'attack {index} worked')\n"
        )  # fmt: skip

    def test_source_links_do_not_reach_the_host(self) -> None:
        secret = self.tempdir() / "secret"
        secret.write_text("canary")
        (self.layout.source / "link").symlink_to(secret)
        (self.layout.source / "etc").symlink_to("/etc/passwd")
        self.assertCompletes(
            "import os\n"
            "for path in ('/src/link', '/src/etc', '/etc/passwd', '/proc/1', '/home', '/root'):\n"
            "    assert not os.path.exists(path), path\n"
        )

    def test_environment_and_descriptors_are_clean(self) -> None:
        os.environ["OC_CANARY"] = "secret"
        self.addCleanup(os.environ.pop, "OC_CANARY")
        read_end, write_end = os.pipe()
        os.set_inheritable(write_end, True)
        self.addCleanup(os.close, read_end)
        self.addCleanup(os.close, write_end)
        self.assertCompletes(
            "import os\n"
            "assert 'OC_CANARY' not in os.environ\n"
            "assert sorted(os.environ) == ['HOME', 'LANG', 'PATH', 'PYTHONDONTWRITEBYTECODE',"
            " 'PYTHONHASHSEED', 'TMPDIR', 'TZ'], sorted(os.environ)\n"
            "opened = []\n"
            "for fd in range(3, 256):\n"
            "    try:\n"
            "        os.fstat(fd)\n"
            "    except OSError:\n"
            "        continue\n"
            "    opened.append(fd)\n"
            "assert not opened, opened\n"
        )

    def test_network_is_absent(self) -> None:
        with socket.create_server(("127.0.0.1", 0)) as server:
            port = server.getsockname()[1]
            name = f"\0oc-test-{os.getpid()}"
            with socket.socket(socket.AF_UNIX) as abstract:
                abstract.bind(name)
                abstract.listen()
                self.assertCompletes(
                    "import socket\n"
                    "def refused(family, address):\n"
                    "    with socket.socket(family) as s:\n"
                    "        s.settimeout(2)\n"
                    "        try:\n"
                    "            s.connect(address)\n"
                    "        except OSError:\n"
                    "            return True\n"
                    "    return False\n"
                    f"assert refused(socket.AF_INET, ('127.0.0.1', {port}))\n"
                    "assert refused(socket.AF_INET, ('192.0.2.1', 443))\n"
                    f"assert refused(socket.AF_UNIX, {name!r})\n"
                    "try:\n"
                    "    socket.getaddrinfo('example.com', 443)\n"
                    "except OSError:\n"
                    "    pass\n"
                    "else:\n"
                    "    raise SystemExit('names resolve')\n"
                )
                server.setblocking(False)
                self.assertRaises(BlockingIOError, server.accept)

    def test_privileges_cannot_be_regained(self) -> None:
        self.assertCompletes(
            "import ctypes, os\n"
            "libc = ctypes.CDLL(None, use_errno=True)\n"
            "assert os.getuid() == os.geteuid() == 65534\n"
            "for flag in (os.CLONE_NEWUSER, os.CLONE_NEWNS, os.CLONE_NEWNET):\n"
            "    try:\n"
            "        os.unshare(flag)\n"
            "    except OSError:\n"
            "        continue\n"
            "    raise SystemExit('unshare worked')\n"
            "assert libc.mount(b'none', b'/work', b'tmpfs', 0, None) != 0\n"
            "assert libc.ptrace(16, 1, 0, 0) != 0\n"
            "for call in (lambda: os.setuid(0), lambda: os.chroot('/work')):\n"
            "    try:\n"
            "        call()\n"
            "    except OSError:\n"
            "        continue\n"
            "    raise SystemExit('privileged call worked')\n"
        )

    def test_timeout_kills_descendants(self) -> None:
        marker = f"oc-marker-{os.getpid()}-timeout"
        receipt = self.script(
            "import os, subprocess, sys, time\n"
            f"child = 'import time; time.sleep(300) # {marker}'\n"
            "subprocess.Popen([sys.executable, '-c', child], start_new_session=True)\n"
            "import signal\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "time.sleep(300)\n",
            limits={"wall_ms": 1500},
        )
        self.assertEqual(receipt["status"], "TIMED_OUT")
        self.assertEqual(receipt["reason_codes"], ["SANDBOX_TIMEOUT"])
        self.assertEqual(processes_with(marker), [])

    def test_background_process_ends_with_the_job(self) -> None:
        marker = f"oc-marker-{os.getpid()}-background"
        started = time.monotonic()
        self.assertCompletes(
            "import subprocess, sys\n"
            f"child = 'import time; time.sleep(300) # {marker}'\n"
            "subprocess.Popen([sys.executable, '-c', child], start_new_session=True)\n"
        )
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual(processes_with(marker), [])

    def test_cancellation(self) -> None:
        cancel = threading.Event()
        timer = threading.Timer(0.5, cancel.set)
        timer.start()
        self.addCleanup(timer.cancel)
        receipt = self.script("import time; time.sleep(300)", cancel=cancel)
        self.assertEqual(receipt["status"], "CANCELLED")
        self.assertIsNone(receipt["exit_code"])

    def test_abandoned_worker_dies_with_its_host(self) -> None:
        marker = f"oc-marker-{os.getpid()}-abandoned"
        write_tree(self.layout.source, {"script.py": b"import time; time.sleep(300)"})
        host = subprocess.Popen(
            [
                sys.executable, "-c",
                "import sys, threading; from pathlib import Path\n"
                "from oc.sandbox.workers import *\n"
                "NamespaceBackend().run((sys.executable, '/src/script.py', sys.argv[2]),"
                " Path(sys.argv[1]), Limits(wall_ms=300_000), threading.Event())",
                str(self.layout.source), marker,
            ],
            env={"PYTHONPATH": str(ROOT / "src"), "HOME": os.environ.get("HOME", "/")},
        )  # fmt: skip
        self.addCleanup(host.wait)
        self.addCleanup(host.kill)
        deadline = time.monotonic() + 20
        while len(processes_with(marker)) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertGreaterEqual(len(processes_with(marker)), 2, "the worker did not start")
        host.send_signal(signal.SIGKILL)
        host.wait()
        while processes_with(marker) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(processes_with(marker), [])

    def test_resource_limits(self) -> None:
        self.assertCompletes(
            "import os\n"
            "def stopped(call):\n"
            "    try:\n"
            "        call()\n"
            "    except (OSError, MemoryError):\n"
            "        return True\n"
            "    return False\n"
            "def fill(path):\n"
            "    with open(path, 'wb', buffering=0) as f:\n"
            "        for _ in range(64):\n"
            "            assert f.write(bytes(1 << 20)) == 1 << 20 or stop()\n"
            "def stop():\n"
            "    raise OSError\n"
            "assert stopped(lambda: fill('/work/x'))\n"
            "assert stopped(lambda: fill('/out/x'))\n"
            "os.unlink('/out/x')\n"
            "assert stopped(lambda: bytearray(1 << 30))\n"
            "def crowd():\n"
            "    for _ in range(50):\n"
            "        if os.fork() == 0:\n"
            "            import time\n"
            "            time.sleep(300)\n"
            "assert stopped(crowd)\n",
            limits={
                "scratch_bytes": 8 << 20,
                "output_bytes": 4 << 20,
                "memory_bytes": 256 << 20,
                "processes": 12,
            },
        )

    def test_cpu_limit(self) -> None:
        receipt = self.script("while True: pass", limits={"cpu_seconds": 1})
        self.assertEqual((receipt["status"], receipt["exit_code"]), ("FAILED", -signal.SIGKILL))

    def test_no_worker_inside_a_worker(self) -> None:
        # There is no loopback and no user namespace here, so the probe itself
        # breaks. That has to end in a refusal with a reason, not a traceback.
        write_tree(
            self.layout.source,
            {
                path.relative_to(ROOT).as_posix(): path.read_bytes()
                for folder in ("src", "contracts")
                for path in (ROOT / folder).rglob("*")
                if path.is_file() and "__pycache__" not in path.parts
            },
        )
        self.assertCompletes(
            "import sys\n"
            "sys.path.insert(0, '/src/src')\n"
            "from oc.core.errors import OcError\n"
            "from oc.sandbox.workers import NamespaceBackend, require_isolation\n"
            "try:\n"
            "    require_isolation(NamespaceBackend())\n"
            "except OcError as error:\n"
            "    assert error.code == 'SANDBOX_ISOLATION_UNAVAILABLE'\n"
            "else:\n"
            "    raise SystemExit('a nested worker claims isolation')\n"
        )

    def test_failed_command(self) -> None:
        receipt = self.script("open('/out/partial', 'w').write('x'); raise SystemExit(3)")
        self.assertEqual((receipt["status"], receipt["exit_code"]), ("FAILED", 3))

    def test_unexpected_outputs(self) -> None:
        for program in (
            "open('/out/surprise', 'w')",
            "import os; os.symlink('/etc/passwd', '/out/r.txt')",
            "import os; os.mkfifo('/out/r.txt')",
            "open(b'/out/\\xff', 'w'); open('/out/r.txt', 'w')",
            "import os; os.mkdir('/out/d'); open('/out/d/f', 'w'); os.chmod('/out/d', 0)",
        ):
            with self.subTest(program=program):
                receipt = self.script(program, expected_outputs=["r.txt"])
                self.assertEqual(receipt["reason_codes"], ["SANDBOX_OUTPUT_UNEXPECTED"])

    def test_combined_stream_capture_budget(self) -> None:
        receipt = self.script(
            "import sys; sys.stdout.write('a'*3000); sys.stderr.write('b'*3000)",
            limits={"output_bytes": 4096},
        )
        self.assertEqual(receipt["reason_codes"], ["SANDBOX_OUTPUT_LIMIT"])
        self.assertIsNone(receipt["stdout_digest"])
        self.assertIsNone(receipt["stderr_digest"])
        self.assertEqual(receipt["artifacts"], [])

    def test_output_inventory_requires_distinct_regular_files(self) -> None:
        receipt = self.script(
            "import os; open('/out/a.txt','w').write('fixture'); "
            "os.link('/out/a.txt','/out/b.txt')",
            expected_outputs=["a.txt", "b.txt"],
        )
        self.assertEqual(receipt["reason_codes"], ["SANDBOX_OUTPUT_UNEXPECTED"])
        self.assertEqual(receipt["artifacts"], [])

    def test_missing_program_is_a_setup_failure(self) -> None:
        with self.assertRaises(OcError) as caught:
            BACKEND.run(
                ("/usr/bin/absent-program",), self.layout.source, Limits(), threading.Event()
            )
        self.assertEqual(caught.exception.code, "SANDBOX_ISOLATION_UNAVAILABLE")


@unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid() == 0, "only for root")
class Root(JobCase):
    def test_root_is_refused(self) -> None:
        self.assertReason("SANDBOX_ISOLATION_UNAVAILABLE", self.run_job, self.job(), BACKEND)


if __name__ == "__main__":
    unittest.main()
