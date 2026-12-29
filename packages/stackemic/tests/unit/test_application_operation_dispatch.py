from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest
from stackemic.adapters.sdk import run_application_operation, run_on_loop


@pytest.mark.asyncio
async def test_operation_uses_bound_application_runner() -> None:
    calls: list[str] = []

    class Coordinator:
        async def run(self, operation):
            calls.append("runner")
            return await operation()

    owner = SimpleNamespace(_application_lifespan_coordinator=Coordinator())
    context = SimpleNamespace(bindings=SimpleNamespace(owner_app=owner))

    async def operation() -> str:
        calls.append("operation")
        return "done"

    assert await run_application_operation(context, operation) == "done"
    assert calls == ["runner", "operation"]


@pytest.mark.asyncio
async def test_operation_falls_back_without_lifespan_binding() -> None:
    context = SimpleNamespace(bindings=SimpleNamespace(owner_app=None))
    loop = asyncio.get_running_loop()

    async def operation() -> asyncio.AbstractEventLoop:
        return asyncio.get_running_loop()

    assert await run_application_operation(context, operation) is loop


@pytest.mark.asyncio
async def test_run_on_loop_rejects_stopped_loop() -> None:
    loop = asyncio.new_event_loop()
    loop.close()

    async def operation() -> None:
        return None

    with pytest.raises(RuntimeError, match="loop is unavailable"):
        await run_on_loop(operation, loop)


@pytest.mark.asyncio
async def test_run_on_loop_cancellation_before_source_task_start() -> None:
    target_loop = asyncio.new_event_loop()
    target_thread = threading.Thread(target=target_loop.run_forever)
    target_thread.start()
    target_blocked = threading.Event()
    target_release = threading.Event()
    operation_started = threading.Event()

    def block_target_loop() -> None:
        target_blocked.set()
        target_release.wait()

    target_loop.call_soon_threadsafe(block_target_loop)
    try:
        assert await asyncio.to_thread(target_blocked.wait, 1)

        async def operation() -> None:
            operation_started.set()

        caller = asyncio.create_task(run_on_loop(operation, target_loop))
        await asyncio.sleep(0)
        caller.cancel()
        await asyncio.sleep(0)
        assert not caller.done()

        target_release.set()
        with pytest.raises(asyncio.CancelledError):
            await caller
        assert not operation_started.is_set()
    finally:
        target_release.set()
        target_loop.call_soon_threadsafe(target_loop.stop)
        target_thread.join(timeout=10)
        target_loop.close()


@pytest.mark.asyncio
async def test_run_on_loop_repeated_cancellation_waits_for_owner_cleanup() -> None:
    target_loop = asyncio.new_event_loop()
    target_thread = threading.Thread(target=target_loop.run_forever)
    target_thread.start()
    operation_started = threading.Event()
    cleanup_started = threading.Event()
    cleanup_done = threading.Event()
    cleanup_release = threading.Event()

    async def operation() -> None:
        try:
            operation_started.set()
            await asyncio.Future()
        finally:
            cleanup_started.set()
            await asyncio.shield(asyncio.to_thread(cleanup_release.wait))
            cleanup_done.set()

    try:
        caller = asyncio.create_task(run_on_loop(operation, target_loop))
        assert await asyncio.to_thread(operation_started.wait, 1)
        caller.cancel()
        caller.cancel()
        await asyncio.sleep(0)
        assert not caller.done()
        assert await asyncio.to_thread(cleanup_started.wait, 1)
        assert not cleanup_done.is_set()

        cleanup_release.set()
        with pytest.raises(asyncio.CancelledError):
            await caller
        assert cleanup_done.is_set()
    finally:
        cleanup_release.set()
        target_loop.call_soon_threadsafe(target_loop.stop)
        target_thread.join(timeout=10)
        target_loop.close()
