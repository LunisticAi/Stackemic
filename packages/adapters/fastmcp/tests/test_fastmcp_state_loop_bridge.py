from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest
from stackemic.adapters.fastmcp.runtime.state import MCPSessionState, _bind_to_loop


@pytest.mark.asyncio
async def test_session_state_callbacks_return_to_native_context_loop() -> None:
    native_loop = asyncio.get_running_loop()
    callback_loops: list[asyncio.AbstractEventLoop] = []
    values: dict[str, object] = {}

    async def get_state(key: str) -> object:
        callback_loops.append(asyncio.get_running_loop())
        return values.get(key)

    async def set_state(key: str, value: object) -> None:
        callback_loops.append(asyncio.get_running_loop())
        values[key] = value

    async def delete_state(key: str) -> None:
        callback_loops.append(asyncio.get_running_loop())
        values.pop(key, None)

    state = MCPSessionState.from_fastmcp_context(
        SimpleNamespace(
            get_state=get_state,
            set_state=set_state,
            delete_state=delete_state,
        ),
        session_id="session-1",
    )

    result: list[object] = []

    def run_foreign_loop() -> None:
        async def use_state() -> None:
            await state.set("key", "value")
            result.append(await state.get("key"))
            await state.delete("key")

        asyncio.run(use_state())

    thread = threading.Thread(target=run_foreign_loop)
    thread.start()
    await asyncio.to_thread(thread.join)

    assert result == ["value"]
    assert callback_loops == [native_loop, native_loop, native_loop]


@pytest.mark.asyncio
async def test_session_state_bridge_rejects_stopped_native_loop() -> None:
    stopped_loop = asyncio.new_event_loop()
    stopped_loop.close()

    async def get_state(_key: str) -> object:
        return None

    bound = _bind_to_loop(get_state, stopped_loop)
    with pytest.raises(RuntimeError, match="loop is unavailable"):
        await bound("key")


@pytest.mark.asyncio
async def test_session_state_cancellation_drains_native_callback() -> None:
    native_loop = asyncio.get_running_loop()
    callback_started = threading.Event()
    cleanup_started = threading.Event()
    caller_done = threading.Event()
    cleanup_release = asyncio.Event()

    async def get_state(_key: str) -> object:
        callback_started.set()
        try:
            await asyncio.sleep(30)
        finally:
            cleanup_started.set()
            await cleanup_release.wait()
        return None

    bound = _bind_to_loop(get_state, native_loop)

    async def foreign_caller() -> None:
        task = asyncio.create_task(bound("key"))
        await asyncio.to_thread(callback_started.wait)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        caller_done.set()

    thread = threading.Thread(target=lambda: asyncio.run(foreign_caller()))
    thread.start()
    assert await asyncio.to_thread(callback_started.wait)
    assert await asyncio.to_thread(cleanup_started.wait)
    assert not caller_done.is_set()
    cleanup_release.set()
    await asyncio.to_thread(thread.join)
    assert caller_done.is_set()
