"""Restart the supervised application runtime after a crash where the manager cannot.

Task Scheduler restarts a task only when it fails to start, never when its running action
crashes. Its task therefore runs this keeper, which runs the service command and restarts
it after an abnormal exit, with the rule of systemd ``Restart=on-abnormal`` and
``RestartSec=10``. Any other exit, such as a clean stop, a startup failure, or a lost
service lock, ends the keeper with the same exit code.

On Windows the service process joins a job object that kills it when the keeper's handle
closes, so ending the task never leaves the runtime running without its keeper.
"""

from __future__ import annotations

import signal
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from typing import Any

RESTART_DELAY_SECONDS = 10.0

# systemd treats these signals as a clean termination, not as a crash.
_CLEAN_SIGNALS = frozenset(
    int(getattr(signal, name)) if hasattr(signal, name) else number
    for name, number in (("SIGHUP", 1), ("SIGINT", 2), ("SIGPIPE", 13), ("SIGTERM", 15))
)
# Windows exit codes at or above this value are NTSTATUS errors: the process crashed.
_NTSTATUS_ERROR = 0xC0000000
# Ctrl+C or Ctrl+Break ended the process; the Windows counterpart of SIGINT.
_STATUS_CONTROL_C_EXIT = 0xC000013A


def crashed(returncode: int) -> bool:
    """Whether an exit code means the process crashed rather than exited."""
    if returncode < 0:
        return -returncode not in _CLEAN_SIGNALS
    return returncode >= _NTSTATUS_ERROR and returncode != _STATUS_CONTROL_C_EXIT


def keep(
    argv: Sequence[str],
    *,
    spawn: Callable[[list[str]], int] | None = None,
    sleep: Callable[[float], Any] = time.sleep,
) -> int:
    """Run ``argv`` until it exits without crashing, and return that exit code."""
    run = run_bound if spawn is None else spawn
    while True:
        returncode = run(list(argv))
        if not crashed(returncode):
            return returncode
        sleep(RESTART_DELAY_SECONDS)


def run_bound(argv: list[str]) -> int:
    """Run ``argv`` to its exit; on Windows the child dies with this process."""
    process = subprocess.Popen(argv)
    if sys.platform == "win32":
        _bind_to_keeper(process)
    return process.wait()


_JOB: Any = None


def _bind_to_keeper(process: subprocess.Popen[Any]) -> None:
    """Put ``process`` in a job object that dies with this keeper (Windows only)."""
    global _JOB
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.SetInformationJobObject.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    )
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)

    if _JOB is None:

        class _BasicLimits(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class _IoCounters(ctypes.Structure):
            _fields_ = [
                (name, ctypes.c_ulonglong)
                for name in (
                    "ReadOperationCount",
                    "WriteOperationCount",
                    "OtherOperationCount",
                    "ReadTransferCount",
                    "WriteTransferCount",
                    "OtherTransferCount",
                )
            ]

        class _ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BasicLimits),
                ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]
        limits = _ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        extended_limit_information = 9  # JobObjectExtendedLimitInformation
        if not kernel32.SetInformationJobObject(
            job, extended_limit_information, ctypes.byref(limits), ctypes.sizeof(limits)
        ):
            raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]
        _JOB = job
    handle = int(process._handle)  # type: ignore[attr-defined]
    if not kernel32.AssignProcessToJobObject(_JOB, handle):
        raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments[:1] != ["--"] or len(arguments) < 2:
        if sys.stderr is not None:  # pythonw.exe has no standard streams
            print(
                "usage: python -m stackemic.runtime.application_service.keeper -- COMMAND [ARG ...]",
                file=sys.stderr,
            )
        return 2
    return keep(arguments[1:])


if __name__ == "__main__":
    raise SystemExit(main())
