from __future__ import annotations

import asyncio
import inspect
from typing import Any


async def maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def run_coro_sync(awaitable: Any) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(awaitable)
    raise RuntimeError(
        "Synchronous policy execution is not supported inside an active event loop. "
        "Use the async pipeline entry point instead."
    )


__all__ = ["maybe_await", "run_coro_sync"]
