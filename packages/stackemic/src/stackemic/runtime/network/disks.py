"""How busy the disks of this machine are, between two readings."""

from __future__ import annotations

import ctypes
import struct
import sys
import time
from pathlib import Path
from typing import Any, Callable

#: A whole physical disk has a ``device`` entry here; partitions, loop, zram, and dm devices do not.
_BLOCK = Path("/sys/block")

_IOCTL_DISK_PERFORMANCE = 0x70020
_PERFORMANCE_BYTES = 88
_IDLE_TIME_OFFSET = 32  # in units of 100 ns
_windows: Any = ctypes  # ``WinDLL`` exists only on Windows


class DiskActivity:
    """The share of the time since the last call in which the busiest physical disk had work.

    A call returns a value from 0.0 to 1.0, or ``None`` when it is not known: at the first call,
    on a machine without disks, after a read error, and on a system other than Linux, macOS, and
    Windows. The counters of the last call stay in the instance.

    Linux counts the time in which a disk had work, and Windows the time in which it had none. macOS counts only the time of each operation,
    so the sum of the read and write times is an upper limit there: operations that run at the
    same time count once each. Linux never uses that sum, which can be many times the busy time.
    """

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._last: tuple[float, dict[str, float]] | None = None

    def __call__(self) -> float | None:
        if sys.platform not in ("linux", "darwin", "win32"):
            return None
        now = self._clock()
        try:
            times = _busy_times(now)
        except (OSError, RuntimeError):
            return None
        last, self._last = self._last, (now, times)
        if last is None or now <= last[0]:
            return None
        before = last[1]
        # A disk that appeared or disappeared has no difference.
        spent = [max(0, value - before[name]) for name, value in times.items() if name in before]
        if not spent:
            return None
        return min(1.0, max(spent) / ((now - last[0]) * 1000.0))


def _idle_time(name: str) -> float:
    """The milliseconds in which the Windows disk ``name`` had no work. It needs no special rights."""

    library = _windows.WinDLL("kernel32", use_last_error=True)
    library.CreateFileW.restype = ctypes.c_void_p
    # Access 0 reads only the state of the disk; share for reading and writing; open existing.
    handle = library.CreateFileW(f"\\\\.\\{name}", 0, 3, None, 3, 0, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        raise OSError(f"{name} cannot be opened: {_windows.get_last_error()}")
    try:
        data = ctypes.create_string_buffer(_PERFORMANCE_BYTES)
        size = ctypes.c_ulong()
        if not library.DeviceIoControl(
            ctypes.c_void_p(handle),
            _IOCTL_DISK_PERFORMANCE,
            None,
            0,
            data,
            _PERFORMANCE_BYTES,
            ctypes.byref(size),
            None,
        ):
            raise OSError(f"{name} does not tell its use: {_windows.get_last_error()}")
    finally:
        library.CloseHandle(ctypes.c_void_p(handle))
    idle: int = struct.unpack_from("<q", data.raw, _IDLE_TIME_OFFSET)[0]
    return idle / 10_000


def _busy_times(now: float) -> dict[str, float]:
    """The milliseconds that each physical disk counted until ``now``, from any start."""

    import psutil  # only a node with a capacity needs it: the core runs without it

    counters = psutil.disk_io_counters(perdisk=True) or {}
    if sys.platform == "darwin":
        return {name: item.read_time + item.write_time for name, item in counters.items()}
    if sys.platform == "win32":
        # The time of Windows beside the idle time follows the clock of the machine, which can be
        # set, so the time of this process counts.
        times = {}
        for name in counters:
            try:
                times[name] = now * 1000.0 - _idle_time(name)
            except OSError:
                continue  # for example a disk that was removed just now
        return times
    return {
        name: item.busy_time
        for name, item in counters.items()
        if (_BLOCK / name / "device").exists()
    }


__all__ = ["DiskActivity"]
