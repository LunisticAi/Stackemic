"""A test guard: network code never checks out a pooled connection on its event loop.

The node network runs on the event loop of the application. A synchronous database call in one
of its coroutines checks out a pooled connection on that loop. When every connection of the pool
is held, for example by requests that wait for a peer, the checkout blocks the loop until the
pool timeout, and the requests that hold the connections can never end: the runtime deadlocks.

The guard listens to every pool checkout. A checkout whose innermost coroutine frame belongs to
``stackemic.runtime.network`` or ``stackemic.mesh`` ran on the event loop, because work that
``asyncio.to_thread`` moves to a worker thread has no coroutine frame on that thread.
"""

from __future__ import annotations

import inspect
import sys
import traceback
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import event
from sqlalchemy.pool import Pool

_SOURCE = Path(__file__).resolve().parents[2] / "src" / "stackemic"
_WATCHED = tuple(f"{_SOURCE / part}/" for part in ("runtime/network", "mesh"))
_ASYNC = inspect.CO_COROUTINE | inspect.CO_ASYNC_GENERATOR | inspect.CO_ITERABLE_COROUTINE


def loop_checkout(frame: Any) -> str | None:
    """The network coroutine that runs this checkout on the event loop, or ``None``.

    Only the innermost coroutine counts: it made the blocking call. A checkout under the coroutine
    of an endpoint or a task of the application is the choice of that code, not of the network.
    """

    while frame is not None:
        code = frame.f_code
        if code.co_flags & _ASYNC:
            if not code.co_filename.startswith(_WATCHED):
                return None
            return f"{Path(code.co_filename).relative_to(_SOURCE)}:{frame.f_lineno} {code.co_name}"
        frame = frame.f_back
    return None


@contextmanager
def no_loop_checkouts() -> Iterator[list[str]]:
    """Collect each checkout that network code makes on its event loop."""

    found: list[str] = []

    def on_checkout(*_args: Any) -> None:
        caller = loop_checkout(sys._getframe(1))
        if caller is not None:
            stack = "".join(traceback.format_stack(sys._getframe(1), limit=12))
            found.append(f"{caller}\n{stack}")

    event.listen(Pool, "checkout", on_checkout)
    try:
        yield found
    finally:
        event.remove(Pool, "checkout", on_checkout)


__all__ = ["loop_checkout", "no_loop_checkouts"]
