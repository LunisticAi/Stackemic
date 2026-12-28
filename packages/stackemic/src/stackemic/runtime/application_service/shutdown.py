"""Bounded stop of one installed application runtime generation.

The first stop request starts a graceful stop: uvicorn closes the listeners, waits
up to the application's ``shutdown_timeout_seconds`` for open requests, cancels the
ones that remain, and runs the application lifespan shutdown. A second stop
request forces the exit and skips what remains of that wait.

Once the server stops serving, or once a stop is forced, the process ends within
``EXIT_DEADLINE_SECONDS``, even when a request ignores its cancellation.
"""

from __future__ import annotations

import itertools
import os
import sys
import threading
from typing import Any, Callable

from stackemic._threads import isolated_thread
from stackemic.runtime.serve.lifecycle import RuntimeLifecycle, StopReason

EXIT_DEADLINE_SECONDS = 5.0


class RuntimeStop:
    """One generation's stop: the first request starts it, a second one forces it."""

    def __init__(
        self,
        *,
        lifecycle: RuntimeLifecycle,
        on_stopping: Callable[[], None],
        on_abandon: Callable[[], None],
        exit_deadline_seconds: float = EXIT_DEADLINE_SECONDS,
    ) -> None:
        self._lifecycle = lifecycle
        self._on_stopping = on_stopping
        self._on_abandon = on_abandon
        self._exit_deadline_seconds = exit_deadline_seconds
        self._server: Any = None
        # A signal handler runs between two steps of the main thread, also while that thread holds
        # this lock, so the same thread must be able to take the lock again.
        self._lock = threading.RLock()
        self._exit_lock = threading.Lock()
        self._finished = threading.Event()
        self._requests = itertools.count()
        self._stopping = False
        self._forced = False
        self._deadline_armed = False

    def attach(self, server: Any) -> None:
        self._server = server

    @property
    def stopping(self) -> bool:
        with self._lock:
            return self._stopping

    @property
    def forced(self) -> bool:
        with self._lock:
            return self._forced

    def request(self, reason: StopReason) -> None:
        """Start a graceful stop. A repeated request leaves the running stop unchanged."""

        self._start(reason, first=self._claim_first())

    def _claim_first(self) -> bool:
        """Return ``True`` for the first stop request only.

        The counter takes one step that no signal can interrupt: a second signal never sees the
        stop as not started.
        """

        with self._lock:
            first = next(self._requests) == 0
            self._stopping = True
        return first

    def _start(self, reason: StopReason, *, first: bool) -> None:
        self._lifecycle.request_stop(reason)
        if first:
            self._on_stopping()
        if self._server is not None:
            self._server.should_exit = True

    def force(self) -> None:
        """End the generation without waiting for its graceful shutdown."""

        with self._lock:
            if self._forced:
                return
            self._forced = True
            self._stopping = True
        if self._server is not None:
            self._server.force_exit = True
            self._server.should_exit = True
        self.arm_exit_deadline()

    def handle_signal(self) -> None:
        """``SIGTERM`` or ``SIGINT``: the first one starts a stop, a later one forces it."""

        if self._claim_first():
            self._start("signal", first=True)
        else:
            self.force()

    def arm_exit_deadline(self) -> None:
        """End the process ``EXIT_DEADLINE_SECONDS`` from now unless it finished first."""

        with self._lock:
            if self._deadline_armed:
                return
            self._deadline_armed = True
        isolated_thread(self._exit_at_deadline, name="stackemic-runtime-exit-deadline").start()

    def finish(self) -> None:
        """Record that the server returned, so the exit deadline no longer applies."""

        with self._exit_lock:
            self._finished.set()

    def _exit_at_deadline(self) -> None:
        if self._finished.wait(self._exit_deadline_seconds):
            return
        with self._exit_lock:
            if self._finished.is_set():
                return
            try:
                self._on_abandon()
            finally:
                for stream in (sys.stdout, sys.stderr):
                    try:
                        stream.flush()
                    except (OSError, ValueError):
                        pass
                # A request that ignores cancellation keeps the event loop from
                # closing; the generation already recorded how it ended.
                os._exit(0)


def build_runtime_server(config: Any, stop: RuntimeStop) -> Any:
    """Return a uvicorn server whose signals and exit go through ``stop``."""

    import uvicorn

    class RuntimeServer(uvicorn.Server):
        def handle_exit(self, sig: int, frame: Any) -> None:
            stop.handle_signal()

        async def serve(self, sockets: Any = None) -> None:
            try:
                await super().serve(sockets=sockets)
            finally:
                stop.arm_exit_deadline()

    server = RuntimeServer(config)
    stop.attach(server)
    return server


__all__ = ["EXIT_DEADLINE_SECONDS", "RuntimeStop", "build_runtime_server"]
