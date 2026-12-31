"""What a worker must guarantee, and the Linux backend that provides it."""

from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from oc.core.errors import OcError
from oc.sandbox._launcher import (
    MAX_FILES,
    MAX_FRAME_HEADER,
    MAX_MEMBER_BYTES,
    OUTPUT_LIMIT,
    SETUP_FAILED,
    STOPPED,
    WORKER_FAILED,
)
from oc.sandbox._supervisor import Ended as Ended
from oc.sandbox._supervisor import exchange as supervise
from oc.sandbox.reasons import SandboxReason as R

# A job runs only on a backend that has demonstrated every one of these.
GUARANTEES = frozenset(
    {
        "hidden_host_files",
        "no_capabilities",
        "no_network",
        "no_new_privileges",
        "non_root",
        "private_processes",
        "read_only_source",
        "resource_limits",
    }
)


@dataclass(frozen=True, slots=True)
class Limits:
    """`memory_bytes` applies to each process, so the total is at most
    memory_bytes x processes plus the scratch and output space."""

    wall_ms: int = 60_000
    cpu_seconds: int = 60
    memory_bytes: int = 1024 * 1024 * 1024
    processes: int = 32
    scratch_bytes: int = 256 * 1024 * 1024
    output_bytes: int = 16 * 1024 * 1024

    def to_dict(self) -> dict[str, int]:
        return {name: getattr(self, name) for name in self.__slots__}


@dataclass(frozen=True, slots=True)
class WorkerResult:
    """`exit_code` is negative for a signal and None if the worker was stopped.

    `special` names outputs that are not regular files. `torn_down` is True only
    if the backend observed that no process of the worker is left.
    """

    ended: Ended
    exit_code: int | None
    stdout: bytes
    stderr: bytes
    files: Mapping[str, bytes]
    special: tuple[str, ...]
    torn_down: bool
    wall_ms: int


@runtime_checkable
class WorkerBackend(Protocol):
    """Runs one program against a read-only source, then disappears.

    The program sees the source at /src, writes scratch to /work and results
    to /out, and starts in /work.
    """

    @property
    def id(self) -> str: ...

    def probe(self) -> frozenset[str]:
        """Guarantees demonstrated on this machine, by trying to break them.

        Raises SANDBOX_ISOLATION_UNAVAILABLE when no worker can start.
        """
        ...

    def run(
        self, argv: tuple[str, ...], source: Path, limits: Limits, cancel: threading.Event
    ) -> WorkerResult: ...


_PROBE = """
import json, os, resource, socket, sys
ok = set()
def fails(call, *args):
    try:
        call(*args)
    except OSError:
        return True
    return False
status = {}
if os.getuid() != 0 and os.geteuid() != 0 and fails(os.setuid, 0):
    ok.add("non_root")
import ctypes
libc = ctypes.CDLL(None, use_errno=True)
if libc.prctl(39, 0, 0, 0, 0) == 1:
    ok.add("no_new_privileges")
if all(libc.prctl(23, c, 0, 0, 0) != 1 for c in range(41)) and fails(os.unshare, os.CLONE_NEWUSER):
    ok.add("no_capabilities")
names = [name for _, name in socket.if_nameindex()]
def connect(host, port):
    with socket.socket() as s:
        s.settimeout(1)
        s.connect((host, port))
listener = ("127.0.0.1", int(sys.argv[1]))
if names == ["lo"] and fails(connect, *listener) and fails(connect, "192.0.2.1", 9):
    ok.add("no_network")
if fails(open, "/src/created", "w") and fails(open, "/src/probe", "a") \\
        and fails(os.chmod, "/src/probe", 0o777) and fails(open, "/usr/created", "w"):
    ok.add("read_only_source")
if not {"etc", "home", "root", "proc", "sys", "run", "var", "tmp", "old"} & set(os.listdir("/")) \\
        and fails(open, "/created", "w") and fails(os.stat, sys.argv[2]):
    ok.add("hidden_host_files")
if os.getppid() == 1 and fails(os.kill, int(sys.argv[3]), 0):
    ok.add("private_processes")
def fill():
    with open("/work/big", "wb") as f:
        for _ in range(64):
            f.write(bytes(1 << 20)); f.flush()
def allocate():
    try:
        bytearray(1 << 32)
    except MemoryError:
        raise OSError from None
def crowd():
    children = []
    try:
        for _ in range(64):
            pid = os.fork()
            if pid == 0:
                import time
                time.sleep(30)
                os._exit(0)
            children.append(pid)
    finally:
        for pid in children:
            os.kill(pid, 9)
if fails(fill) and fails(allocate) and fails(crowd):
    ok.add("resource_limits")
with open("/out/probe.json", "w") as f:
    json.dump(sorted(ok), f)
"""


def _runtime() -> tuple[list[str], dict[str, str]]:
    """Read-only directories a Python worker needs, and top-level links into them."""
    paths = ["/usr"]
    base = str(Path(sys.base_prefix).resolve())
    if Path(base) in (Path("/"), Path.home(), *Path.home().parents):
        raise OcError(R.SANDBOX_ISOLATION_UNAVAILABLE, "the interpreter's prefix is too broad")
    links: dict[str, str] = {}
    for name in ("bin", "lib", "lib64", "lib32", "sbin"):
        path = Path("/", name)
        if path.is_symlink():
            links["/" + name] = os.readlink(path)  # noqa: PTH115 - keep a relative target as is
        elif path.is_dir():
            paths.append(str(path))
    if not any(Path(base).is_relative_to(path) for path in paths):
        paths.append(base)
    return paths, links


class NamespaceBackend:
    """Unprivileged Linux namespaces. See `_launcher.py` for what each step does.

    It shares the host kernel, so it does not contain a kernel exploit.
    """

    id = "linux-namespaces"
    _GRACE_SECONDS = 10

    def check_private_roots(self, roots: tuple[Path, ...]) -> None:
        """Trusted runtime mounts must not expose any controller-owned job data."""
        runtime, _ = _runtime()
        for root in roots:
            if any(
                root.is_relative_to(directory) or Path(directory).is_relative_to(root)
                for directory in runtime
            ):
                raise OcError(
                    R.SANDBOX_ISOLATION_UNAVAILABLE, "a job directory overlaps the mounted runtime"
                )

    def probe(self) -> frozenset[str]:
        try:
            return _probe_namespaces()
        except (OSError, subprocess.SubprocessError) as error:
            raise OcError(
                R.SANDBOX_ISOLATION_UNAVAILABLE, f"the self-test failed: {type(error).__name__}"
            ) from None

    def run(
        self, argv: tuple[str, ...], source: Path, limits: Limits, cancel: threading.Event
    ) -> WorkerResult:
        if sys.platform != "linux":
            raise OcError(R.SANDBOX_ISOLATION_UNAVAILABLE, "this backend needs Linux")
        if os.geteuid() == 0:
            # As host root the process limit is not enforced and a mistake costs more.
            raise OcError(R.SANDBOX_ISOLATION_UNAVAILABLE, "run as an unprivileged user, not root")
        runtime, links = _runtime()
        spec = {
            "argv": list(argv),
            "env": {
                "HOME": "/work",
                "LANG": "C.UTF-8",
                "PATH": "/usr/bin",
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONHASHSEED": "0",
                "TMPDIR": "/work",
                "TZ": "UTC",
            },
            "links": links,
            "output_bytes": limits.output_bytes,
            "parent": os.getpid(),
            "rlimits": {
                "AS": limits.memory_bytes,
                "CORE": 0,
                "CPU": limits.cpu_seconds,
                # This also limits each stdout/stderr memory file.
                "FSIZE": min(limits.scratch_bytes, limits.output_bytes),
                "MEMLOCK": 0,
                "NOFILE": 256,
                "NPROC": limits.processes,
            },
            "runtime": runtime,
            "scratch_bytes": limits.scratch_bytes,
            "source": str(source.resolve(strict=True)),
        }
        launcher = str(Path(__file__).with_name("_launcher.py"))
        if cancel.is_set():
            return WorkerResult(Ended.CANCELLED, None, b"", b"", {}, (), True, 0)
        started = time.monotonic()
        try:
            process = subprocess.Popen(
                [os.path.realpath(sys.executable), "-I", "-S", launcher],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                close_fds=True,
                env={},
                cwd="/",
                start_new_session=True,
            )
        except OSError:
            raise OcError(R.SANDBOX_ISOLATION_UNAVAILABLE, "could not start the launcher") from None
        captured = supervise(
            process,
            json.dumps(spec).encode(),
            cancel,
            deadline=started + limits.wall_ms / 1000,
            stdout_limit=8 + MAX_FRAME_HEADER + limits.output_bytes,
            diagnostics_limit=4096,
            shutdown_seconds=self._GRACE_SECONDS,
        )
        wall_ms = int((time.monotonic() - started) * 1000)
        code, ended = captured.returncode, captured.ended
        if ended is Ended.EXITED:
            if code == SETUP_FAILED:
                raise OcError(
                    R.SANDBOX_ISOLATION_UNAVAILABLE,
                    "the worker could not be isolated: "
                    + captured.diagnostics.decode("utf-8", "replace")[:300],
                )
            if code == 0:
                return self._decode(captured.output, True, wall_ms, limits.output_bytes)
            ended = Ended.OUTPUT_LIMIT if code == OUTPUT_LIMIT else Ended.CRASHED
        acknowledged = code in (0, STOPPED, OUTPUT_LIMIT, WORKER_FAILED)
        return WorkerResult(ended, None, b"", b"", {}, (), acknowledged, wall_ms)

    @staticmethod
    def _decode(
        output: bytes | bytearray,
        torn_down: bool,
        wall_ms: int,
        output_limit: int,
    ) -> WorkerResult:
        try:
            (length,) = struct.unpack_from(">Q", output)
            offset = 8 + length
            if length > MAX_FRAME_HEADER or offset > len(output):
                raise ValueError
            if len(output) - offset > output_limit:
                return WorkerResult(Ended.OUTPUT_LIMIT, None, b"", b"", {}, (), torn_down, wall_ms)
            header = json.loads(output[8:offset])
            if (
                not isinstance(header["files"], list)
                or len(header["files"]) > MAX_FILES
                or type(header["exit_code"]) is not int
            ):
                raise ValueError
            streams = header["streams"]
            if not isinstance(streams, list) or len(streams) != 2:
                raise ValueError
            seen = set()
            regular: list[dict[str, Any]] = []
            special: list[dict[str, Any]] = []
            for item in header["files"]:
                path, kind, size = item["path"], item["kind"], item["size"]
                if (
                    not isinstance(path, str)
                    or path in seen
                    or kind not in ("file", "special")
                    or type(size) is not int
                    or not 0 <= size <= MAX_MEMBER_BYTES
                    or (kind == "special" and size != 0)
                ):
                    raise ValueError
                seen.add(path)
                (regular if kind == "file" else special).append(item)
            parts: list[bytes] = []
            for size in (*streams, *(item["size"] for item in regular)):
                if type(size) is not int or not 0 <= size <= min(
                    MAX_MEMBER_BYTES, len(output) - offset
                ):
                    raise ValueError
                parts.append(bytes(memoryview(output)[offset : offset + size]))
                offset += size
            if offset != len(output):
                raise ValueError
        except (struct.error, ValueError, KeyError, TypeError, RecursionError):
            return WorkerResult(Ended.CRASHED, None, b"", b"", {}, (), torn_down, wall_ms)
        return WorkerResult(
            ended=Ended.EXITED,
            exit_code=header["exit_code"],
            stdout=parts[0],
            stderr=parts[1],
            files={item["path"]: data for item, data in zip(regular, parts[2:], strict=True)},
            special=tuple(item["path"] for item in special),
            torn_down=torn_down,
            wall_ms=wall_ms,
        )


@cache
def _probe_namespaces() -> frozenset[str]:
    import socket
    import tempfile

    with tempfile.TemporaryDirectory(prefix="oc-probe-") as directory, socket.socket() as listener:
        source = Path(directory).resolve()
        (source / "probe").write_text(_PROBE)
        # Reachable from the host, so the worker failing to connect means something.
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        with socket.create_connection(("127.0.0.1", port), timeout=5):
            pass
        limits = Limits(
            wall_ms=30_000, processes=16, scratch_bytes=32 << 20, memory_bytes=512 << 20
        )
        result = NamespaceBackend().run(
            (os.path.realpath(sys.executable), "-I", "/src/probe",
             str(port), str(source), str(os.getpid())),
            source, limits, threading.Event(),
        )  # fmt: skip
    if (
        result.ended is not Ended.EXITED
        or result.exit_code != 0
        or "probe.json" not in result.files
        or not result.torn_down
    ):
        raise OcError(R.SANDBOX_ISOLATION_UNAVAILABLE, "the isolation self-test did not finish")
    try:
        shown = json.loads(result.files["probe.json"])
        if not isinstance(shown, list) or any(not isinstance(item, str) for item in shown):
            raise ValueError
    except (ValueError, RecursionError):
        raise OcError(
            R.SANDBOX_ISOLATION_UNAVAILABLE, "the isolation self-test was invalid"
        ) from None
    return frozenset(shown) & GUARANTEES


def require_isolation(backend: WorkerBackend) -> frozenset[str]:
    """The backend's guarantees, or SANDBOX_ISOLATION_UNAVAILABLE if any is missing."""
    shown = backend.probe()
    if missing := GUARANTEES - shown:
        raise OcError(
            R.SANDBOX_ISOLATION_UNAVAILABLE, "not demonstrated: " + ", ".join(sorted(missing))
        )
    return shown
