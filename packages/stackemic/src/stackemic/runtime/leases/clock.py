"""Clocks for lease deadlines."""

from __future__ import annotations

import sys
import time

__all__ = ["ManualClock", "boot_clock"]


def boot_clock() -> float:
    """Seconds on a clock that never goes back and keeps counting while the machine sleeps."""
    if sys.platform.startswith("linux"):
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    if sys.platform == "darwin":
        # On macOS, CLOCK_MONOTONIC continues to increment while the system is asleep.
        return time.clock_gettime(time.CLOCK_MONOTONIC)
    return time.monotonic()


class ManualClock:
    """A clock for tests: calling it returns the value that ``advance`` sets."""

    def __init__(self, start: float = 0.0) -> None:
        self._now = float(start)

    def __call__(self) -> float:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now += float(seconds)
