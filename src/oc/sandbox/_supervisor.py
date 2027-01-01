"""Bound the trusted Linux launcher transport and its shutdown wait."""

from __future__ import annotations

import contextlib
import os
import selectors
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from enum import StrEnum
from typing import IO


class Ended(StrEnum):
    EXITED = "EXITED"
    TIMED_OUT = "TIMED_OUT"
    CANCELLED = "CANCELLED"
    CRASHED = "CRASHED"
    OUTPUT_LIMIT = "OUTPUT_LIMIT"


@dataclass(frozen=True, slots=True)
class Exchange:
    ended: Ended
    output: bytearray
    diagnostics: bytearray
    returncode: int | None


def _kill_and_reap(process: subprocess.Popen[bytes], timeout: float) -> None:
    if process.poll() is None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        # Reap when possible. A blocked kernel task is never a cleanup acknowledgement.
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=timeout)


def exchange(
    process: subprocess.Popen[bytes],
    request: bytes,
    cancel: threading.Event,
    *,
    deadline: float,
    stdout_limit: int,
    diagnostics_limit: int,
    shutdown_seconds: float,
) -> Exchange:
    """The launcher has its own process group and three dedicated pipes."""
    stdin, stdout, stderr = process.stdin, process.stdout, process.stderr
    if stdin is None or stdout is None or stderr is None:
        for pipe in (stdin, stdout, stderr):
            if pipe is not None:
                pipe.close()
        _kill_and_reap(process, shutdown_seconds)
        return Exchange(Ended.CRASHED, bytearray(), bytearray(), process.returncode)
    output, diagnostics = bytearray(), bytearray()
    buffers = {stdout: (output, stdout_limit), stderr: (diagnostics, diagnostics_limit)}
    sent, ended = 0, Ended.EXITED
    shutdown_deadline = None

    with selectors.DefaultSelector() as selector:
        for pipe in (stdin, stdout, stderr):
            os.set_blocking(pipe.fileno(), False)
            selector.register(
                pipe, selectors.EVENT_WRITE if pipe is stdin else selectors.EVENT_READ
            )

        def close(pipe: IO[bytes]) -> None:
            selector.unregister(pipe)
            pipe.close()

        try:
            while selector.get_map() or process.poll() is None:
                now = time.monotonic()
                if ended is Ended.EXITED:
                    if cancel.is_set():
                        ended = Ended.CANCELLED
                    elif now >= deadline:
                        ended = Ended.TIMED_OUT
                if ended is not Ended.EXITED:
                    if shutdown_deadline is None:
                        shutdown_deadline = now + shutdown_seconds
                        process.terminate()
                        if not stdin.closed:
                            close(stdin)
                    if now >= shutdown_deadline:
                        break
                until = deadline if shutdown_deadline is None else shutdown_deadline
                for event, _ in selector.select(max(0, min(0.02, until - now))):
                    if event.fileobj is stdin:
                        try:
                            sent += os.write(event.fd, request[sent : sent + 65536])
                        except BrokenPipeError:
                            close(stdin)
                        except BlockingIOError:
                            continue
                        else:
                            if sent == len(request):
                                close(stdin)
                        continue
                    pipe = stdout if event.fileobj is stdout else stderr
                    target, limit = buffers[pipe]
                    try:
                        chunk = os.read(event.fd, 65536)
                    except BlockingIOError:
                        continue
                    if not chunk:
                        close(pipe)
                    elif ended is Ended.EXITED and len(target) + len(chunk) <= limit:
                        target.extend(chunk)
                    elif ended is Ended.EXITED:
                        ended = Ended.OUTPUT_LIMIT
        except OSError:
            ended = Ended.CRASHED
        finally:
            stdin.close()
            stdout.close()
            stderr.close()
            _kill_and_reap(process, shutdown_seconds)

    if ended is Ended.EXITED:
        if cancel.is_set():
            ended = Ended.CANCELLED
        elif time.monotonic() >= deadline:
            ended = Ended.TIMED_OUT
    return Exchange(ended, output, diagnostics, process.returncode)
