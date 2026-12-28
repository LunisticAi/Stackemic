"""Start one approved command and stop its whole process tree when it must end."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Mapping, Sequence
from typing import IO

from stackemic._threads import isolated_thread
from stackemic.core.errors import ExecutionCancelledError
from stackemic.orbits import cancellation_requested

from .errors import CommandNotFoundError, CommandOutputLimitError, CommandTimeoutError
from .types import CommandResult

_CHUNK = 65536
_POLL_SECONDS = 0.1
"""How fast a cancellation is seen. The end of a command wakes the wait at once."""
_DRAIN_SECONDS = 2.0
"""How long a child process may keep the output open after the command ended."""
_GRACE_SECONDS = 2.0
"""How long a stopped tree has to end before it is killed."""


class _Output:
    """Reads one output stream of a process and keeps at most ``limit`` bytes of it."""

    def __init__(self, limit: int, truncate: bool, wake: threading.Event) -> None:
        self.limit = limit
        self.truncate = truncate
        self.parts: list[bytes] = []
        self.size = 0
        self.exceeded = False
        self._wake = wake

    def read(self, stream: IO[bytes]) -> None:
        with stream:
            while chunk := os.read(stream.fileno(), _CHUNK):
                room = max(0, self.limit - self.size)
                self.size += len(chunk)
                if room:
                    self.parts.append(chunk[:room])
                if self.size > self.limit and not self.truncate:
                    self.exceeded = True
                    self._wake.set()
                    return

    @property
    def data(self) -> bytes:
        return b"".join(self.parts)


def _feed(stream: IO[bytes], data: bytes) -> None:
    try:
        with stream:
            stream.write(data)
    except (BrokenPipeError, OSError):
        # The program ended or closed its input; its exit code tells the result.
        pass


def _signal(process: subprocess.Popen[bytes], number: int) -> bool:
    """Signal the process group. ``False`` when no process is left in it."""
    try:
        os.killpg(process.pid, number)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def _stop_tree(process: subprocess.Popen[bytes]) -> None:
    """Ask the whole tree to end, so that Git removes its lock files, then force it."""
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True, check=False
        )
    elif _signal(process, signal.SIGTERM):
        deadline = time.monotonic() + _GRACE_SECONDS
        while time.monotonic() < deadline and _signal(process, 0):
            process.poll()  # Reaps the leader; a dead leader would keep the group alive.
            time.sleep(0.02)
        _signal(process, signal.SIGKILL)
    process.kill()
    process.wait()


def _join(readers: Sequence[threading.Thread]) -> None:
    deadline = time.monotonic() + _DRAIN_SECONDS
    for reader in readers:
        reader.join(max(0.0, deadline - time.monotonic()))


def _start(
    argv: Sequence[str], cwd: str, environment: Mapping[str, str], piped: bool
) -> subprocess.Popen[bytes]:
    # The name exists only on Windows, where it separates the tree from the console signals.
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    try:
        return subprocess.Popen(
            list(argv),
            cwd=cwd,
            env=dict(environment),
            stdin=subprocess.PIPE if piped else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=sys.platform != "win32",
            creationflags=flags,
        )
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        raise CommandNotFoundError(f"{argv[0]} cannot start: {reason}") from exc


def run_process(
    argv: Sequence[str],
    *,
    working_directory: str,
    environment: Mapping[str, str],
    data: bytes | None,
    timeout: float,
    output_limit: int,
    truncate: bool = False,
) -> CommandResult:
    """Run ``argv`` to its end and return its output."""
    if cancellation_requested():
        raise ExecutionCancelledError(f"{argv[0]} did not start: its caller was cancelled")
    process = _start(argv, working_directory, environment, data is not None)
    wake = threading.Event()
    stdout = _Output(output_limit, truncate, wake)
    stderr = _Output(output_limit, truncate, wake)
    readers = [
        isolated_thread(stdout.read, process.stdout, name="command-stdout"),
        isolated_thread(stderr.read, process.stderr, name="command-stderr"),
    ]
    threads = [*readers, isolated_thread(_reap, process, wake, name="command-reap")]
    if data is not None:
        threads.append(isolated_thread(_feed, process.stdin, data, name="command-stdin"))
    for thread in threads:
        thread.start()

    deadline = time.monotonic() + timeout
    timed_out = False
    try:
        while not wake.wait(min(_POLL_SECONDS, max(0.0, deadline - time.monotonic()))):
            if cancellation_requested():
                raise ExecutionCancelledError(f"{argv[0]} stopped: its caller was cancelled")
            if time.monotonic() >= deadline:
                timed_out = True
                break
        if not timed_out:
            _join(readers)
    except BaseException:
        _stop_tree(process)
        _join(readers)
        raise
    exceeded = stdout.exceeded or stderr.exceeded
    if timed_out or exceeded or any(reader.is_alive() for reader in readers):
        _stop_tree(process)
        _join(readers)
    result = CommandResult(
        tuple(argv), process.returncode, stdout.data, stderr.data, stdout.size, stderr.size
    )
    if timed_out:
        raise CommandTimeoutError(f"{argv[0]} ran longer than {timeout:g} seconds", result=result)
    if exceeded:
        raise CommandOutputLimitError(
            f"{argv[0]} wrote more than {output_limit} bytes", result=result
        )
    return result


def _reap(process: subprocess.Popen[bytes], wake: threading.Event) -> None:
    process.wait()
    wake.set()


__all__ = ["run_process"]
