"""Event-loop lag measurement for the persistent application runtime."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

logger = logging.getLogger("stackemic.runtime.application_service")


class EventLoopLagMonitor:
    """Measure how late the serving event loop wakes up and warn on stalls.

    Synchronous work on the serving loop delays every HTTP, MCP, and listener
    lease request. The monitor sleeps for ``interval_seconds`` and records how
    much later than requested it wakes up.
    """

    def __init__(
        self,
        *,
        interval_seconds: float = 0.25,
        warning_threshold_seconds: float = 1.0,
    ) -> None:
        if interval_seconds <= 0 or warning_threshold_seconds <= 0:
            raise ValueError("Event loop monitor timings must be positive.")
        self.interval_seconds = float(interval_seconds)
        self.warning_threshold_seconds = float(warning_threshold_seconds)
        self._task: asyncio.Task[None] | None = None
        self._last_lag_seconds = 0.0
        self._max_lag_seconds = 0.0
        self._stalls = 0

    def start(self) -> None:
        """Start measuring on the running loop; later calls do nothing."""

        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(
                self._run(),
                name="stackemic-event-loop-lag-monitor",
            )

    async def close(self) -> None:
        task = self._task
        self._task = None
        if task is None or task is asyncio.current_task():
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    def snapshot(self) -> dict[str, Any]:
        return {
            "last_lag_seconds": round(self._last_lag_seconds, 3),
            "max_lag_seconds": round(self._max_lag_seconds, 3),
            "stalls": self._stalls,
            "warning_threshold_seconds": self.warning_threshold_seconds,
        }

    async def _run(self) -> None:
        expected_wake = time.monotonic() + self.interval_seconds
        while True:
            await asyncio.sleep(self.interval_seconds)
            now = time.monotonic()
            lag = max(0.0, now - expected_wake)
            expected_wake = now + self.interval_seconds
            self._last_lag_seconds = lag
            self._max_lag_seconds = max(self._max_lag_seconds, lag)
            if lag >= self.warning_threshold_seconds:
                self._stalls += 1
                logger.warning(
                    "Application runtime event loop stalled for %.1f s. HTTP, MCP, and "
                    "listener lease requests waited for that time. Move long synchronous "
                    "work off the serving loop.",
                    lag,
                )


__all__ = ["EventLoopLagMonitor"]
