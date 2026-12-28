"""Run peer work on the event loop that owns it, whatever loop the caller runs on."""

from __future__ import annotations

import asyncio
from typing import Awaitable, Callable, TypeVar

from .errors import PeerUnavailableError

T = TypeVar("T")


async def _call(opener: Callable[[], Awaitable[T]]) -> T:
    return await opener()


async def run_on_loop(
    loop: asyncio.AbstractEventLoop | None, opener: Callable[[], Awaitable[T]]
) -> T:
    """Await ``opener()`` on ``loop``; a caller on another loop waits for the result.

    Peer connections, streams, locks, and pending dials belong to the loop that runs the node
    network. A caller on another loop, such as an endpoint on the execution portal, would wait
    on futures that its own loop never wakes. ``run_coroutine_threadsafe`` copies the context
    variables of the caller, so the tenant scope and the endpoint context reach the work, and
    cancelling the caller cancels the work. ``loop=None`` runs the work on the caller's loop.
    """

    if loop is None or asyncio.get_running_loop() is loop:
        return await opener()
    if loop.is_closed() or not loop.is_running():
        raise PeerUnavailableError("the node network loop is not running")
    return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(_call(opener), loop))


__all__ = ["run_on_loop"]
