from __future__ import annotations

import asyncio
import contextvars
import os
import threading
from collections.abc import Iterator

import pytest

pytest.importorskip("cryptography")

from stackemic.mesh import LocalNetwork, LocalTransport, PeerChannel, PeerUnavailableError
from stackemic.mesh.loop import run_on_loop

ALPN = b"stackemic/peer/2"
request_tag: contextvars.ContextVar[str] = contextvars.ContextVar("request_tag", default="none")


@pytest.fixture
def owner_loop() -> Iterator[asyncio.AbstractEventLoop]:
    """An event loop on its own thread, as the node network runs beside the execution portal."""

    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    try:
        yield loop
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.close()


async def running_loop() -> asyncio.AbstractEventLoop:
    return asyncio.get_running_loop()


async def test_work_runs_on_the_caller_loop_when_it_owns_the_work():
    here = asyncio.get_running_loop()
    assert await run_on_loop(here, running_loop) is here
    assert await run_on_loop(None, running_loop) is here


async def test_work_from_another_loop_runs_on_the_owner_loop(owner_loop):
    assert await run_on_loop(owner_loop, running_loop) is owner_loop


async def test_the_caller_context_reaches_the_owner_loop(owner_loop):
    async def read_tag() -> str:
        return request_tag.get()

    request_tag.set("tenant-a")
    assert await run_on_loop(owner_loop, read_tag) == "tenant-a"


async def test_an_error_on_the_owner_loop_reaches_the_caller(owner_loop):
    async def fail() -> None:
        raise PeerUnavailableError("peer is unavailable")

    with pytest.raises(PeerUnavailableError, match="peer is unavailable"):
        await run_on_loop(owner_loop, fail)


async def test_cancelling_the_caller_cancels_the_work_on_the_owner_loop(owner_loop):
    started, cancelled = threading.Event(), threading.Event()

    async def wait_forever() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    task = asyncio.ensure_future(run_on_loop(owner_loop, wait_forever))
    await asyncio.to_thread(started.wait, 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await asyncio.to_thread(cancelled.wait, 5)


async def test_a_stopped_owner_loop_refuses_the_work():
    stopped = asyncio.new_event_loop()
    try:
        with pytest.raises(PeerUnavailableError, match="not running"):
            await run_on_loop(stopped, running_loop)
    finally:
        stopped.close()
    with pytest.raises(PeerUnavailableError, match="not running"):
        await run_on_loop(stopped, running_loop)


async def test_a_channel_opened_on_one_loop_works_from_another(owner_loop):
    async def open_pair() -> tuple[PeerChannel, PeerChannel]:
        transport = LocalTransport(LocalNetwork())
        a = await transport.bind(secret_key=os.urandom(32), alpns=(ALPN,))
        b = await transport.bind(secret_key=os.urandom(32), alpns=(ALPN,))
        client = await a.connect(b.address(), ALPN)
        server = await b.accept()
        opened = await client.open_stream()
        accepted = await server.accept_stream()

        def make(stream, node_id: str) -> PeerChannel:
            return PeerChannel(stream, node_id=node_id, max_bytes=1024, path=lambda: "local")

        return make(opened, b.node_id), make(accepted, a.node_id)

    left, right = await run_on_loop(owner_loop, open_pair)

    async def echo() -> None:
        message = await right.receive()
        await right.send_text(f"echo {message.data}")
        await right.close()

    echoing = asyncio.run_coroutine_threadsafe(echo(), owner_loop)
    await left.send_text("hi")
    assert (await asyncio.wait_for(left.receive(), 5)).data == "echo hi"
    assert [message async for message in left] == []
    assert left.closed
    await asyncio.wrap_future(echoing)
