"""Application start and stop hooks with the reason for each transition."""

from __future__ import annotations

import asyncio
import inspect
import logging
import threading
from dataclasses import dataclass, replace
from typing import Any, Callable, Literal, TypeVar, get_args

from stackemic._threads import isolated_thread

StartReason = Literal[
    "direct",
    "client",
    "upgrade",
    "supervisor_autostart",
    "supervisor_request",
    "crash_restart",
]
StopReason = Literal["shutdown", "signal", "runtime_stop", "upgrade_handoff", "job_runtime_failed"]
ControlStopReason = Literal["runtime_stop", "upgrade_handoff"]
PreviousExit = Literal["clean", "crash"]

START_REASONS: frozenset[str] = frozenset(get_args(StartReason))
STOP_REASONS: frozenset[str] = frozenset(get_args(StopReason))
CONTROL_STOP_REASONS: frozenset[str] = frozenset(get_args(ControlStopReason))

_LOGGER = logging.getLogger("stackemic.runtime.lifecycle")
_Hook = TypeVar("_Hook", bound=Callable[..., Any])


@dataclass(frozen=True)
class RuntimeStartEvent:
    """Why the application process started.

    ``runtime_id`` and the ``previous_*`` fields are set only inside an installed
    application runtime. A plain ASGI server reports ``reason="direct"``.
    """

    reason: StartReason
    app_name: str
    runtime_id: str | None
    previous_runtime_id: str | None
    previous_exit: PreviousExit | None


@dataclass(frozen=True)
class RuntimeStopEvent:
    """Why the application process is stopping."""

    reason: StopReason
    app_name: str
    runtime_id: str | None


class RuntimeLifecycle:
    """Own the start/stop hooks of one Stackemic application."""

    def __init__(self) -> None:
        self._start_hooks: list[Callable[[RuntimeStartEvent], Any]] = []
        self._stop_hooks: list[Callable[[RuntimeStopEvent], Any]] = []
        # A stop signal can interrupt the thread that holds this lock and ask for it again.
        self._lock = threading.RLock()
        self._bound_start: RuntimeStartEvent | None = None
        self._stop_reason: StopReason | None = None
        self._merged: list[RuntimeLifecycle] = []
        self._preserved: list[tuple[str, RuntimeLifecycle]] = []
        self._host_stop: Callable[[StopReason], None] | None = None
        self.is_preserved = False

    def on_start(self, hook: _Hook) -> _Hook:
        if not callable(hook):
            raise TypeError("on_start hook must be callable.")
        self._start_hooks.append(hook)
        return hook

    def on_stop(self, hook: _Hook) -> _Hook:
        if not callable(hook):
            raise TypeError("on_stop hook must be callable.")
        self._stop_hooks.append(hook)
        return hook

    def include_merged(self, child: RuntimeLifecycle) -> None:
        """Run a merged child application's hooks inside this application's lifespan."""

        self._merged.append(child)

    def include_preserved(self, child: RuntimeLifecycle, *, app_name: str) -> None:
        """Forward start and stop reasons to a preserved child with its own lifespan."""

        self._preserved.append((app_name, child))
        child.is_preserved = True

    def bind_start(self, event: RuntimeStartEvent) -> None:
        """Set the start event for the next lifespan of this application."""

        if event.reason not in START_REASONS:
            raise ValueError(f"Unknown runtime start reason '{event.reason}'.")
        with self._lock:
            self._bound_start = event
        for app_name, child in self._preserved:
            child.bind_start(replace(event, app_name=app_name))

    def request_stop(self, reason: StopReason) -> None:
        """Record why the running lifespan stops. The first recorded reason wins."""

        if reason not in STOP_REASONS:
            raise ValueError(f"Unknown runtime stop reason '{reason}'.")
        with self._lock:
            if self._stop_reason is None:
                self._stop_reason = reason
        for _app_name, child in self._preserved:
            child.request_stop(reason)

    def bind_host_stop(self, stop: Callable[[StopReason], None]) -> None:
        """Let the process host stop this application, as an installed runtime does."""

        with self._lock:
            self._host_stop = stop

    def request_host_stop(self, reason: StopReason) -> bool:
        """Ask the process host for a graceful stop; return ``False`` without a host.

        An installed application runtime binds its host: the generation stops with
        ``reason``, and the supervisor or the next client call starts a new one.
        """

        if reason not in STOP_REASONS:
            raise ValueError(f"Unknown runtime stop reason '{reason}'.")
        with self._lock:
            stop = self._host_stop
        if stop is None:
            return False
        stop(reason)
        return True

    @property
    def stop_reason(self) -> StopReason | None:
        with self._lock:
            return self._stop_reason

    async def run_start(self, *, app_name: str) -> RuntimeStartEvent:
        """Run start hooks in registration order. A hook failure fails startup."""

        with self._lock:
            event = self._bound_start or RuntimeStartEvent(
                reason="direct",
                app_name=app_name,
                runtime_id=None,
                previous_runtime_id=None,
                previous_exit=None,
            )
            self._bound_start = None
            self._stop_reason = None
        for hook in self._start_chain():
            await _call(hook, event)
        return event

    def _start_chain(self) -> list[Callable[[RuntimeStartEvent], Any]]:
        chain = [hook for child in self._merged for hook in child._start_chain()]
        return [*chain, *self._start_hooks]

    def _stop_chain(self) -> list[Callable[[RuntimeStopEvent], Any]]:
        chain = [hook for child in reversed(self._merged) for hook in child._stop_chain()]
        return [*self._stop_hooks, *chain]

    async def run_stop(self, *, start: RuntimeStartEvent, timeout_seconds: float) -> None:
        """Run stop hooks in registration order inside one shared deadline.

        Failures and timeouts are logged and never stop later hooks or the shutdown.
        """

        with self._lock:
            reason: StopReason = self._stop_reason or "shutdown"
        event = RuntimeStopEvent(
            reason=reason,
            app_name=start.app_name,
            runtime_id=start.runtime_id,
        )
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, float(timeout_seconds))
        for hook in self._stop_chain():
            name = _hook_name(hook)
            remaining = deadline - loop.time()
            if remaining <= 0:
                _LOGGER.error("Stop hook %s skipped: stop hooks timed out.", name)
                continue
            task = asyncio.ensure_future(_call(hook, event))
            try:
                done, _pending = await asyncio.wait({task}, timeout=remaining)
            except asyncio.CancelledError:
                task.cancel()
                raise
            if not done:
                task.cancel()
                await asyncio.wait({task})
                _LOGGER.error("Stop hook %s timed out after the shutdown timeout.", name)
            elif task.cancelled():
                # The hook awaited work that the stop cancelled, such as a drained job.
                _LOGGER.error("Stop hook %s was cancelled.", name)
            elif task.exception() is not None:
                _LOGGER.error("Stop hook %s failed.", name, exc_info=task.exception())


async def _call(hook: Callable[[Any], Any], event: Any) -> None:
    if inspect.iscoroutinefunction(hook):
        await hook(event)
        return
    result = await _call_in_daemon_thread(hook, event)
    if inspect.isawaitable(result):
        await result


async def _call_in_daemon_thread(hook: Callable[[Any], Any], event: Any) -> Any:
    """Run a sync hook off the event loop without blocking interpreter exit.

    The default executor is joined by ``asyncio.run``; a timed-out blocking hook
    there would hold the process open past the shutdown timeout.
    """

    loop = asyncio.get_running_loop()
    future: asyncio.Future[Any] = loop.create_future()

    def settle(outcome: Callable[[], None]) -> None:
        if not future.done():
            outcome()

    def target() -> None:
        try:
            result = hook(event)
        except BaseException as exc:  # noqa: BLE001 - delivered to the awaiting task
            failure = exc

            def deliver() -> None:
                settle(lambda: future.set_exception(failure))

        else:

            def deliver() -> None:
                settle(lambda: future.set_result(result))

        try:
            loop.call_soon_threadsafe(deliver)
        except RuntimeError:
            pass

    isolated_thread(target, name=f"stackemic-lifecycle-{_hook_name(hook)}").start()
    return await future


def _hook_name(hook: Callable[..., Any]) -> str:
    return str(getattr(hook, "__qualname__", None) or repr(hook))


__all__ = [
    "CONTROL_STOP_REASONS",
    "ControlStopReason",
    "PreviousExit",
    "RuntimeLifecycle",
    "RuntimeStartEvent",
    "RuntimeStopEvent",
    "START_REASONS",
    "STOP_REASONS",
    "StartReason",
    "StopReason",
]
