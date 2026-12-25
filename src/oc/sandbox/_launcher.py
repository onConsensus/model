"""Builds one isolated worker on Linux. Runs as its own process, never imported.

    host backend ─► launcher ─► init (PID 1 of the worker) ─► workload

The launcher enters new user, mount, PID, network, IPC and UTS namespaces. Init
builds a private root that holds only the read-only runtime and source and two
size-limited memory file systems, starts the workload without any capability,
kills everything when it ends, and returns the files left in /out. Because the
root lives in the namespaces, the kernel removes all of it with the last process.

Any setup failure exits with SETUP_FAILED before the workload starts. This file
uses only the standard library and imports nothing from `oc`, so it can run
with `python -I -S`.
"""

import contextlib
import ctypes
import fcntl
import json
import os
import platform
import resource
import select
import signal
import stat
import struct
import sys

SETUP_FAILED = 97
WORKER_ID = 65534  # nobody

MS_RDONLY, MS_NOSUID, MS_NODEV = 1, 2, 4
MS_REMOUNT, MS_BIND, MS_REC, MS_PRIVATE = 32, 4096, 16384, 1 << 18
MNT_DETACH = 2
PR_SET_PDEATHSIG, PR_CAPBSET_DROP, PR_SET_NO_NEW_PRIVS = 1, 24, 38
PR_CAP_AMBIENT, PR_CAP_AMBIENT_CLEAR_ALL = 47, 4
MOUNT_ATTR_RDONLY, MOUNT_ATTR_NOSUID, MOUNT_ATTR_NODEV = 1, 2, 4
AT_FDCWD, AT_RECURSIVE = -100, 0x8000
KEYCTL_JOIN_SESSION_KEYRING = 1
# syscall numbers without a wrapper in every supported libc
SYSCALLS = {
    "x86_64": {"pivot_root": 155, "mount_setattr": 442, "keyctl": 250, "capset": 126},
    "aarch64": {"pivot_root": 41, "mount_setattr": 442, "keyctl": 219, "capset": 91},
}

libc = ctypes.CDLL(None, use_errno=True)


def check(result: int, what: str) -> int:
    if result < 0:
        raise OSError(ctypes.get_errno(), what)
    return result


def syscall(name: str, *args: object) -> int:
    number = SYSCALLS[platform.machine()][name]
    return check(libc.syscall(ctypes.c_long(number), *args), name)


def mount(source: str, target: str, kind: str | None, flags: int, data: str | None = None) -> None:
    encoded = [None if x is None else os.fsencode(x) for x in (source, target, kind, data)]
    result = libc.mount(encoded[0], encoded[1], encoded[2], ctypes.c_ulong(flags), encoded[3])
    check(result, f"mount {target}")


def prctl(option: int, *args: int) -> None:
    padded = [ctypes.c_ulong(a) for a in (*args, 0, 0, 0, 0)[:4]]
    check(libc.prctl(option, *padded), f"prctl {option}")


def write(path: str, text: str) -> None:
    with open(path, "w") as stream:  # noqa: PTH123
        stream.write(text)


def bind_read_only(source: str, target: str, *, device: bool = False) -> None:
    mount(source, target, None, MS_BIND | MS_REC)
    attributes = MOUNT_ATTR_RDONLY | MOUNT_ATTR_NOSUID | (0 if device else MOUNT_ATTR_NODEV)
    request = ctypes.create_string_buffer(struct.pack("QQQQ", attributes, 0, 0, 0))
    syscall(
        "mount_setattr", ctypes.c_int(AT_FDCWD), os.fsencode(target),
        ctypes.c_uint(AT_RECURSIVE), request, ctypes.c_size_t(32),
    )  # fmt: skip


def enter_namespaces() -> None:
    outer_uid, outer_gid = os.getuid(), os.getgid()
    os.unshare(
        os.CLONE_NEWUSER | os.CLONE_NEWNS | os.CLONE_NEWPID
        | os.CLONE_NEWNET | os.CLONE_NEWIPC | os.CLONE_NEWUTS
    )  # fmt: skip
    write("/proc/self/setgroups", "deny")
    write("/proc/self/uid_map", f"{WORKER_ID} {outer_uid} 1")
    write("/proc/self/gid_map", f"{WORKER_ID} {outer_gid} 1")
    # A workload that could make its own namespace would regain capabilities in it.
    write("/proc/sys/user/max_user_namespaces", "0")
    with open("/proc/sys/user/max_user_namespaces") as stream:  # noqa: PTH123
        if stream.read().strip() != "0":
            raise OSError("nested user namespaces stay possible")


def build_root(spec: dict) -> None:  # type: ignore[type-arg]
    """Replace the file system with one that holds only what the spec names."""
    mount("none", "/", None, MS_REC | MS_PRIVATE)
    # Any existing directory will do: the mount hides it only in this namespace.
    mount("tmpfs", "/tmp", "tmpfs", MS_NOSUID | MS_NODEV, "size=1m,mode=0755")  # noqa: S108
    os.chdir("/tmp")  # noqa: S108
    os.mkdir("old")  # noqa: PTH102
    syscall("pivot_root", b".", b"old")
    os.chdir("/")

    for link, target in spec["links"].items():
        os.symlink(target, link)  # noqa: PTH211
    for path in spec["runtime"]:
        os.makedirs(path, exist_ok=True)  # noqa: PTH103
        bind_read_only("/old" + path, path)
    os.mkdir("/src")  # noqa: PTH102
    bind_read_only("/old" + spec["source"], "/src")
    os.mkdir("/dev")  # noqa: PTH102
    for name in ("null", "zero", "urandom"):
        write(f"/dev/{name}", "")
        bind_read_only(f"/old/dev/{name}", f"/dev/{name}", device=True)
    os.symlink("/work", "/dev/shm")  # noqa: PTH211, S108 - shared memory counts as scratch
    for path, size in (("/work", spec["scratch_bytes"]), ("/out", spec["output_bytes"])):
        os.mkdir(path)  # noqa: PTH102
        options = f"size={size},nr_inodes=4096,mode=0700"
        mount("tmpfs", path, "tmpfs", MS_NOSUID | MS_NODEV, options)

    check(libc.umount2(b"/old", MNT_DETACH), "umount old root")
    os.rmdir("/old")  # noqa: PTH106
    mount("none", "/", None, MS_REMOUNT | MS_BIND | MS_RDONLY | MS_NOSUID | MS_NODEV)


def run_workload(spec: dict, stdout: int, stderr: int, failed: int) -> None:  # type: ignore[type-arg]
    """Drop every privilege, then become the workload. Never returns.

    `failed` is closed by exec, so anything still able to write to it did not start.
    """
    os.setsid()
    null = os.open("/dev/null", os.O_RDONLY)
    os.dup2(null, 0)
    os.dup2(stdout, 1)
    os.dup2(stderr, 2)
    os.closerange(3, failed)
    os.closerange(failed + 1, 2**31 - 1)
    limits = spec["rlimits"]
    for name, value in limits.items():
        resource.setrlimit(getattr(resource, "RLIMIT_" + name), (value, value))
    prctl(PR_CAP_AMBIENT, PR_CAP_AMBIENT_CLEAR_ALL)
    for capability in range(64):
        if libc.prctl(PR_CAPBSET_DROP, ctypes.c_ulong(capability), 0, 0, 0) < 0:
            break  # past the last capability this kernel knows
    header = struct.pack("Ii", 0x20080522, 0)  # _LINUX_CAPABILITY_VERSION_3, this process
    syscall("capset", header, b"\0" * 24)
    prctl(PR_SET_NO_NEW_PRIVS, 1)
    for number in (signal.SIGPIPE, signal.SIGXFSZ):
        signal.signal(number, signal.SIG_DFL)
    os.chdir("/work")
    os.execve(spec["argv"][0], spec["argv"], spec["env"])  # noqa: S606


def collect(directory: str) -> tuple[list[dict[str, object]], list[bytes]]:
    """Read /out after every other process is dead, so nothing can change under us."""
    records: list[dict[str, object]] = []
    contents: list[bytes] = []
    for here, names, files in os.walk(directory):
        for name in sorted([*names, *files]):
            path = f"{here}/{name}"
            mode = os.lstat(path).st_mode  # noqa: PTH116
            relative = os.path.relpath(path, directory)
            if stat.S_ISDIR(mode):
                os.chmod(path, 0o700)  # noqa: PTH101, S103
                continue
            text = os.fsencode(relative).decode("utf-8", "backslashreplace")
            if not stat.S_ISREG(mode):
                records.append({"path": text, "kind": "special", "size": 0})
                continue
            os.chmod(path, 0o600)  # noqa: PTH101
            with open(path, "rb") as stream:  # noqa: PTH123
                data = stream.read()
            records.append({"path": text, "kind": "file", "size": len(data)})
            contents.append(data)
    return records, contents


def read_memfd(handle: int) -> bytes:
    os.lseek(handle, 0, os.SEEK_SET)
    with os.fdopen(handle, "rb") as stream:
        return stream.read()


def init(spec: dict, launcher_alive: int) -> None:  # type: ignore[type-arg]
    """PID 1 of the worker. Writes the result to standard output."""
    prctl(PR_SET_PDEATHSIG, signal.SIGKILL)
    if select.select([launcher_alive], [], [], 0)[0]:
        raise OSError("the launcher is gone")  # it died before the line above took effect
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    check(libc.sethostname(b"worker", ctypes.c_size_t(6)), "sethostname")
    syscall("keyctl", ctypes.c_long(KEYCTL_JOIN_SESSION_KEYRING), None)
    build_root(spec)
    stdout, stderr = os.memfd_create("stdout"), os.memfd_create("stderr")

    failure, failed = os.pipe()
    workload = os.fork()
    if workload == 0:
        failed = fcntl.fcntl(failed, fcntl.F_DUPFD_CLOEXEC, 100)
        try:
            run_workload(spec, stdout, stderr, failed)
        except BaseException as error:  # noqa: BLE001 - never return into init's code
            os.write(failed, f"workload: {error}".encode()[:512])
        os._exit(SETUP_FAILED)
    os.close(failed)
    with os.fdopen(failure, "rb") as stream:
        if message := stream.read():
            raise OSError(message.decode())

    status = None
    while status is None:
        pid, value = os.wait()  # orphans are reaped here too
        if pid == workload:
            status = value
    with contextlib.suppress(ProcessLookupError):
        os.kill(-1, signal.SIGKILL)
    with contextlib.suppress(ChildProcessError):
        while True:
            os.wait()

    records, contents = collect("/out")
    streams = [read_memfd(stdout), read_memfd(stderr)]
    header = {
        "exit_code": os.waitstatus_to_exitcode(status),
        "files": records,
        "streams": [len(data) for data in streams],
    }
    encoded = json.dumps(header).encode()
    with os.fdopen(1, "wb") as out:
        out.write(struct.pack(">Q", len(encoded)) + encoded)
        for data in (*streams, *contents):
            out.write(data)


def main() -> int:
    spec = json.load(sys.stdin)
    enter_namespaces()  # before prctl: a change of credentials clears the setting
    prctl(PR_SET_PDEATHSIG, signal.SIGKILL)
    if os.getppid() != spec["parent"]:
        raise OSError("the host process is gone")
    launcher_alive, _held_open = os.pipe()
    child = os.fork()
    if child == 0:
        os.close(_held_open)
        code = SETUP_FAILED
        try:
            init(spec, launcher_alive)
            code = 0
        except BaseException as error:  # noqa: BLE001 - PID 1 must exit, not raise
            os.write(2, f"{type(error).__name__}: {error}\n".encode())
        os._exit(code)

    def stop(_signum: int, _frame: object) -> None:
        with contextlib.suppress(ProcessLookupError):
            os.kill(child, signal.SIGKILL)

    signal.signal(signal.SIGTERM, stop)
    # waitpid returns for PID 1 only once the kernel has reaped the whole namespace.
    _, status = os.waitpid(child, 0)
    return os.waitstatus_to_exitcode(status) & 0xFF


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:  # noqa: BLE001
        sys.stderr.write(f"{type(error).__name__}: {error}\n")
        sys.exit(SETUP_FAILED)
