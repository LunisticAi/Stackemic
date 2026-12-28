"""Dispatch managed adapter operations onto application-owned resources."""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import threading
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar, cast

T = TypeVar("T")


async def run_on_loop(
    operation: Callable[[], Awaitable[T]],
    loop: asyncio.AbstractEventLoop,
) -> T:
    """Run operation on loop and drain owner task after caller cancellation."""
    if asyncio.get_running_loop() is loop:
        return await operation()
    if loop.is_closed() or not loop.is_running():
        raise RuntimeError("Target application loop is unavailable.")
    operation_context = contextvars.copy_context()
    outcome: concurrent.futures.Future[T] = concurrent.futures.Future()
    task_holder: list[asyncio.Task[T]] = []
    cancel_lock = threading.Lock()
    cancel_requested = False

    def finish(task: asyncio.Task[T]) -> None:
        if task.cancelled():
            outcome.cancel()
        else:
            error = task.exception()
            if error is not None:
                outcome.set_exception(error)
            else:
                outcome.set_result(task.result())

    def start() -> None:
        async def invoke_operation() -> T:
            return await operation()

        coroutine = invoke_operation()
        task: asyncio.Task[T] = operation_context.run(lambda: loop.create_task(coroutine))
        task_holder.append(task)
        task.add_done_callback(finish)
        with cancel_lock:
            requested = cancel_requested
        if requested:
            task.cancel()

    try:
        loop.call_soon_threadsafe(start)
    except BaseException:
        raise
    wrapped = asyncio.wrap_future(outcome)
    try:
        return await asyncio.shield(wrapped)
    except asyncio.CancelledError:
        with cancel_lock:
            cancel_requested = True

        def cancel_task() -> None:
            if task_holder:
                task_holder[0].cancel()

        try:
            loop.call_soon_threadsafe(cancel_task)
        except RuntimeError:
            pass
        while not outcome.done():
            try:
                await asyncio.shield(wrapped)
            except (asyncio.CancelledError, concurrent.futures.CancelledError):
                continue
        raise


async def run_application_operation(
    context: Any,
    operation: Callable[[], Awaitable[T]],
) -> T:
    """Run one complete managed operation on the application's resource loop.

    Native adapter callbacks stay on their transport loop until they have
    extracted request context.  The bound lifespan coordinator then moves the
    executor call, stream consumption, and result conversion as one unit.
    """
    bindings = getattr(context, "bindings", None)
    owner = getattr(bindings, "owner_app", None)
    coordinator = getattr(owner, "_application_lifespan_coordinator", None)
    runner = getattr(coordinator, "run", None)
    if callable(runner):
        return cast(T, await runner(operation))
    return await operation()


__all__ = ["run_application_operation", "run_on_loop"]
