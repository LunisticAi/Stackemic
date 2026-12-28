"""Shared application lifespan leasing for native adapter entrypoints."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from stackemic._threads import isolated_thread

_LOGGER = logging.getLogger("stackemic.runtime.lifecycle")


class _LeaseStart:
    """One request for a lease, and the end of that request when its caller is cancelled.

    The lifespan starts and stops on the owner loop, in another thread. A process can end directly
    after the cancellation of the caller, so the caller waits here until a start that nobody uses
    ran its shutdown.
    """

    def __init__(self, coordinator: ApplicationLifespanCoordinator) -> None:
        self._coordinator = coordinator
        self._caller_loop = asyncio.get_running_loop()
        self._ended = asyncio.Event()
        self._began = False

    async def acquire(self) -> bool:
        self._began = True
        try:
            return await self._coordinator._acquire_on_owner()
        except BaseException:
            self._end_with(self._coordinator._closing_owner_task())
            raise

    async def release(self, owns_lease: Any) -> None:
        try:
            await self._coordinator._release_unobserved_acquire(owns_lease)
        finally:
            self._end_with(None)

    async def wait_until_ended(self) -> None:
        """Wait for the shutdown of a cancelled start, within the shutdown time of the app."""

        timeout = float(getattr(self._coordinator.instance, "shutdown_timeout_seconds", 5.0))
        try:
            async with asyncio.timeout(timeout):
                await self._coordinator._submit(self._end_if_never_began)
                await self._ended.wait()
        except TimeoutError:
            _LOGGER.warning(
                "The cancelled start of app '%s' did not end within %g s, so its shutdown steps "
                "can be incomplete. Raise shutdown_timeout_seconds if they need more time.",
                getattr(self._coordinator.instance, "name", "app"),
                timeout,
            )

    async def _end_if_never_began(self) -> None:
        # The owner loop runs this after the first step of `acquire`, or after its cancellation.
        if not self._began:
            self._end_with(None)

    def _end_with(self, owner_task: asyncio.Task[Any] | None) -> None:
        if owner_task is not None:
            owner_task.add_done_callback(lambda _task: self._end_with(None))
            return
        try:
            self._caller_loop.call_soon_threadsafe(self._ended.set)
        except RuntimeError:  # the loop of the caller closed meanwhile
            pass


class ApplicationLifespanCoordinator:
    """Keep one assembled application alive while native clients hold leases.

    Lifespan ownership runs on one private event loop.  Native entrypoints can
    therefore lease one application concurrently from independent event loops,
    while the lifespan context is still entered and exited by one task.
    """

    def __init__(self, instance: Any, primary: Any, lifespan: Any | None = None) -> None:
        self.instance = instance
        self.primary = primary
        self.lifespan = lifespan
        self._thread_lock = threading.Lock()
        self._owner_thread: threading.Thread | None = None
        self._owner_loop: asyncio.AbstractEventLoop | None = None
        self._owner_loop_ready: threading.Event | None = None
        self._owner_loop_done: threading.Event | None = None
        self._owner_loop_stopping = False
        self._submissions = 0
        self._leases = 0
        self._owner_task: asyncio.Task[Any] | None = None
        self._owner_release: asyncio.Event | None = None
        self._owner_started: asyncio.Future[None] | None = None
        self._owner_closing = False
        self._resource_loop: asyncio.AbstractEventLoop | None = None
        self._resource_loop_persistent = False
        self._resource_loop_closed = False
        self._resource_ready: asyncio.Future[None] | None = None
        self._resource_closing = False

    @asynccontextmanager
    async def lease(self) -> AsyncIterator[None]:
        start = _LeaseStart(self)
        try:
            owns_lease = await self._acquire(start)
        except asyncio.CancelledError:
            await start.wait_until_ended()
            raise
        try:
            yield
        finally:
            await self._release(owns_lease)

    async def _acquire(self, start: _LeaseStart | None = None) -> bool:
        start = start or _LeaseStart(self)
        return bool(
            await self._submit(
                start.acquire,
                cancel_on_cancel=True,
                on_unobserved_result=start.release,
            )
        )

    async def _release_unobserved_acquire(self, owns_lease: Any) -> None:
        if owns_lease:
            await self._release_on_owner()

    async def _acquire_on_owner(self) -> bool:
        current = asyncio.current_task()
        while True:
            owner_task = self._owner_task
            if owner_task is not None:
                if owner_task is current:
                    return False
                if self._owner_closing or owner_task.done():
                    try:
                        await asyncio.shield(owner_task)
                    finally:
                        if owner_task.done():
                            self._clear_owner(owner_task)
                    continue

                self._leases += 1
                started = self._owner_started
                assert started is not None
                break

            state = getattr(self.instance, "runtime_state", None)
            if bool(getattr(state, "lifespan_active", False)):
                if self._resource_closing:
                    raise RuntimeError("Stackemic application lifespan is closing.")
                ready = self._resource_ready
                if ready is not None:

                    async def wait_ready() -> None:
                        await asyncio.shield(ready)

                    await self.run(wait_ready)
                return False

            router = getattr(self.primary, "router", None)
            lifespan = self.lifespan or getattr(router, "lifespan_context", None)
            if not callable(lifespan):
                return False

            release = asyncio.Event()
            started = asyncio.get_running_loop().create_future()
            owner_task = asyncio.create_task(
                self._run_owner(lifespan, release, started),
                name=f"stackemic-lifespan:{getattr(self.instance, 'name', 'app')}",
            )
            owner_task.add_done_callback(self._owner_done)
            self._owner_task = owner_task
            self._owner_release = release
            self._owner_started = started
            self._owner_closing = False
            self._leases = 1
            break

        try:
            await asyncio.shield(started)
        except BaseException:
            self._drop_lease(owner_task)
            raise
        return True

    async def _run_owner(
        self,
        lifespan: Any,
        release: asyncio.Event,
        started: asyncio.Future[None],
    ) -> None:
        try:
            self.begin_resource_start(asyncio.get_running_loop())
            async with lifespan(self.primary):
                self.mark_resource_ready()
                if not started.done():
                    started.set_result(None)
                await release.wait()
                self.mark_resource_closing()
        except BaseException as exc:
            if not started.done():
                if isinstance(exc, asyncio.CancelledError):
                    started.cancel()
                else:
                    started.set_exception(exc)
            raise

    def record_resource_loop(
        self,
        loop: asyncio.AbstractEventLoop,
        *,
        persistent: bool | None = None,
    ) -> None:
        """Record loop owning application resources for cross-loop dispatch."""
        if loop.is_closed():
            raise RuntimeError("Stackemic application resource loop is closed.")
        if persistent is None:
            persistent = self._owner_task is not asyncio.current_task()
        self._resource_loop = loop
        self._resource_loop_persistent = persistent
        self._resource_loop_closed = False
        self._resource_closing = False

    def begin_resource_start(self, loop: asyncio.AbstractEventLoop) -> None:
        """Create readiness handshake for one admitted application start."""
        self.record_resource_loop(loop)
        ready = loop.create_future()
        ready.add_done_callback(
            lambda future: future.exception() if future.done() and not future.cancelled() else None
        )
        self._resource_ready = ready

    def mark_resource_ready(self) -> None:
        ready = self._resource_ready
        if ready is not None and not ready.done():
            ready.set_result(None)

    def mark_resource_failed(self, error: BaseException) -> None:
        ready = self._resource_ready
        if ready is not None and not ready.done():
            ready.set_exception(error)

    def mark_resource_closing(self) -> None:
        self._resource_closing = True

    async def run(self, operation: Any) -> Any:
        """Run managed operation on recorded application resource loop."""
        caller_loop = asyncio.get_running_loop()
        loop = self._resource_loop
        if loop is None:
            return await operation()
        if (
            loop.is_closed()
            or self._resource_loop_closed
            or self._resource_closing
            or not loop.is_running()
        ):
            raise RuntimeError("Stackemic application resource loop is unavailable.")
        if loop is caller_loop:
            return await operation()
        from .application import run_on_loop

        return await run_on_loop(operation, loop)

    def close_resource_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Mark resource loop unusable after its application lifespan exits."""
        if self._resource_loop is not loop:
            return
        if self._resource_loop_persistent:
            self._resource_loop_closed = True
        else:
            self._resource_loop = None
            self._resource_loop_closed = False

    async def _release(self, owns_lease: bool) -> None:
        if not owns_lease:
            return
        await self._submit(self._release_on_owner)

    async def _release_on_owner(self) -> None:
        owner_task = self._owner_task
        if owner_task is None:
            return
        self._drop_lease(owner_task)
        if self._leases > 0:
            return
        try:
            await asyncio.shield(owner_task)
        finally:
            if owner_task.done():
                self._clear_owner(owner_task)
            else:
                owner_task.add_done_callback(self._owner_done)
            self._schedule_owner_loop_stop()

    def _closing_owner_task(self) -> asyncio.Task[Any] | None:
        owner_task = self._owner_task
        return owner_task if self._owner_closing and owner_task is not None else None

    def _drop_lease(self, owner_task: asyncio.Task[Any]) -> None:
        if self._owner_task is not owner_task:
            return
        if self._leases > 0:
            self._leases -= 1
        if self._leases > 0:
            return
        self._owner_closing = True
        release = self._owner_release
        if release is not None:
            release.set()
        if owner_task.done():
            self._clear_owner(owner_task)

    def _owner_done(self, owner_task: asyncio.Task[Any]) -> None:
        if self._owner_task is not owner_task or self._leases != 0:
            return
        self._clear_owner(owner_task)
        self._schedule_owner_loop_stop()

    def _clear_owner(self, owner_task: asyncio.Task[Any]) -> None:
        if self._owner_task is not owner_task:
            return
        started = self._owner_started
        if started is not None and started.done() and not started.cancelled():
            started.exception()
        self._owner_task = None
        self._owner_release = None
        self._owner_started = None
        self._owner_closing = False
        self._leases = 0

    def _schedule_owner_loop_stop(self) -> None:
        loop = self._owner_loop
        if loop is None or not loop.is_running():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is not loop:
            # A submission that finished before its done callback was added runs that
            # callback on the caller's thread. Scheduling on the owner loop from there
            # is not thread-safe and does not wake an idle loop, so hand the check over.
            try:
                loop.call_soon_threadsafe(self._schedule_owner_loop_stop)
            except RuntimeError:  # the loop closed meanwhile
                pass
            return

        # A final release invokes this method from its own owner-loop task.
        # Do not wait for that task in the idle check: the task cannot finish
        # until this method returns.  Re-arm check after task completion.
        current = asyncio.current_task(loop)
        if current is not None:
            current.add_done_callback(lambda _task: self._schedule_owner_loop_stop())
            return

        def stop_if_idle() -> None:
            with self._thread_lock:
                if (
                    self._owner_loop is not loop
                    or self._owner_loop_stopping
                    or self._owner_task is not None
                    or self._leases != 0
                    or self._submissions != 0
                ):
                    return
                self._owner_loop_stopping = True
            loop.stop()

        loop.call_later(0, stop_if_idle)

    async def _submit(
        self,
        operation: Any,
        *,
        cancel_on_cancel: bool = False,
        on_unobserved_result: Any | None = None,
    ) -> Any:
        caller_loop = asyncio.get_running_loop()
        loop = self._ensure_owner_loop()
        future = None
        cleanup_lock = threading.Lock()
        cleanup_scheduled = False

        waiter: asyncio.Future[Any] = caller_loop.create_future()
        source_state_lock = threading.Lock()
        source_done = False
        source_succeeded = False
        source_result: Any = None

        def schedule_unobserved_result(result: Any) -> None:
            nonlocal cleanup_scheduled
            if on_unobserved_result is None:
                return
            with cleanup_lock:
                if cleanup_scheduled:
                    return
                cleanup_scheduled = True

            def run_cleanup() -> None:
                asyncio.create_task(on_unobserved_result(result))

            try:
                loop.call_soon_threadsafe(run_cleanup)
            except RuntimeError:
                return

        def handle_unobserved_source(source: Any) -> None:
            if source.cancelled():
                return
            try:
                error = source.exception()
            except BaseException:
                return
            if error is None:
                schedule_unobserved_result(source.result())

        def handle_unobserved_source_state() -> None:
            with source_state_lock:
                if not source_done or not source_succeeded:
                    return
                result = source_result
            schedule_unobserved_result(result)

        async def track_source() -> Any:
            nonlocal source_done, source_result, source_succeeded
            try:
                result = await operation()
            except BaseException:
                with source_state_lock:
                    source_done = True
                    source_succeeded = False
                raise
            with source_state_lock:
                source_done = True
                source_succeeded = True
                source_result = result
            if waiter.done():
                schedule_unobserved_result(result)
            return result

        def complete(source: Any) -> None:
            self._release_submission(loop)

            def transfer() -> None:
                if waiter.done():
                    handle_unobserved_source(source)
                    handle_unobserved_source_state()
                    return
                if source.cancelled():
                    waiter.cancel()
                    return
                error = source.exception()
                if error is not None:
                    waiter.set_exception(error)
                else:
                    waiter.set_result(source.result())

            try:
                caller_loop.call_soon_threadsafe(transfer)
            except RuntimeError:
                # Caller loop may close after cancellation.  Owner work must
                # still finish and release its reservation.
                handle_unobserved_source(source)
                handle_unobserved_source_state()
                return

        try:
            future = asyncio.run_coroutine_threadsafe(track_source(), loop)
            future.add_done_callback(complete)
            # Caller cancellation must not cancel owner lifecycle work.  This
            # keeps shared startup and cleanup alive for remaining leases.
            return await waiter
        except BaseException:
            if future is None:
                self._release_submission(loop)
            elif cancel_on_cancel:
                future.cancel()
            if future is not None and future.done():
                handle_unobserved_source(future)
            handle_unobserved_source_state()
            raise

    def _ensure_owner_loop(self) -> asyncio.AbstractEventLoop:
        while True:
            with self._thread_lock:
                loop = self._owner_loop
                if loop is not None and loop.is_running() and not self._owner_loop_stopping:
                    self._submissions += 1
                    return loop

                thread = self._owner_thread
                ready = self._owner_loop_ready
                done = self._owner_loop_done
                if thread is None or not thread.is_alive():
                    ready = threading.Event()
                    done = threading.Event()
                    self._owner_loop_ready = ready
                    self._owner_loop_done = done
                    self._owner_loop_stopping = False
                    thread = isolated_thread(
                        self._run_owner_loop,
                        ready,
                        done,
                        name=f"stackemic-lifespan-loop:{getattr(self.instance, 'name', 'app')}",
                    )
                    self._owner_thread = thread
                    thread.start()

            if self._owner_loop_stopping and done is not None:
                done.wait()
            elif ready is not None:
                ready.wait()

    def _release_submission(self, loop: asyncio.AbstractEventLoop) -> None:
        with self._thread_lock:
            if self._owner_loop is not loop:
                return
            if self._submissions > 0:
                self._submissions -= 1
        self._schedule_owner_loop_stop()

    def _run_owner_loop(self, ready: threading.Event, done: threading.Event) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        with self._thread_lock:
            self._owner_loop = loop

        def mark_ready() -> None:
            ready.set()

        loop.call_soon(mark_ready)
        try:
            loop.run_forever()
        finally:
            if self._resource_loop is loop and not self._resource_loop_persistent:
                self._resource_loop = None
                self._resource_loop_closed = False
            loop.close()
            with self._thread_lock:
                if self._owner_loop is loop:
                    self._owner_loop = None
                    self._owner_thread = None
                    self._owner_loop_ready = None
                    self._owner_loop_done = None
                    self._owner_loop_stopping = False
                    self._submissions = 0
            done.set()


def bind_application_lifespan(
    instance: Any,
    primary: Any,
    lifespan: Any | None = None,
) -> ApplicationLifespanCoordinator:
    """Bind or refresh shared lifecycle coordinator for one application."""
    coordinator = getattr(instance, "_application_lifespan_coordinator", None)
    if coordinator is None:
        coordinator = ApplicationLifespanCoordinator(instance, primary, lifespan)
        setattr(instance, "_application_lifespan_coordinator", coordinator)
    else:
        coordinator.primary = primary
        if lifespan is not None:
            coordinator.lifespan = lifespan
    return coordinator


def application_lifespan_for(
    instance: Any,
    primary: Any | None = None,
) -> ApplicationLifespanCoordinator | None:
    """Return bound coordinator when application has an assembled primary target."""
    target = (
        primary
        or getattr(instance, "app", None)
        or getattr(instance, "_primary_adapter_target", None)
    )
    if target is None:
        return None
    return bind_application_lifespan(instance, target)


__all__ = [
    "ApplicationLifespanCoordinator",
    "application_lifespan_for",
    "bind_application_lifespan",
]
