"""Release native iroh objects outside the garbage collector.

iroh wakes a waiting call from one of its own threads while it holds the lock of the connection.
Python code runs on that thread then, so the garbage collector can run there too. A native object
that it frees needs the lock of the connection, which its thread already holds, and the thread
waits for itself. It also keeps the lock of the binding, so the next call on the event loop stops
the whole process.

A native object is therefore only queued where Python drops it, and one thread, which never runs
inside a native call of iroh, frees it.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from functools import partial, wraps
from queue import SimpleQueue
from typing import Any

from iroh import iroh_ffi
from stackemic._threads import isolated_thread

logger = logging.getLogger("stackemic.network.iroh")

# ``SimpleQueue.put`` is reentrant: a finalizer may call it at any point of any thread.
_queue: SimpleQueue[Callable[[], Any]] = SimpleQueue()
_start_lock = threading.Lock()
_thread: threading.Thread | None = None
_installed = False


def _run() -> None:
    while True:
        release = _queue.get()
        try:
            release()
        except Exception:
            logger.warning("a native iroh object was not released", exc_info=True)
        # The next ``get`` can wait for long, and must not keep the object.
        del release


def _defer_finalizer(cls: type) -> None:
    finalize = cls.__dict__["__del__"]

    def __del__(self: Any) -> None:
        # The queue keeps the object alive until its finalizer has run. Python calls ``__del__``
        # once for each object, so the object does not come back here.
        _queue.put(partial(finalize, self))

    cls.__del__ = __del__  # type: ignore[attr-defined]


def _defer_future_release() -> None:
    call = iroh_ffi._uniffi_rust_call_async

    @wraps(call)
    async def call_async(
        rust_future: Any, poll: Any, complete: Any, free: Any, lift: Any, error_converter: Any
    ) -> Any:
        # A call that the collector destroys frees its future in ``finally``.
        def release(future: Any) -> None:
            _queue.put(partial(free, future))

        return await call(rust_future, poll, complete, release, lift, error_converter)

    iroh_ffi._uniffi_rust_call_async = call_async


def release_outside_the_collector() -> None:
    """Route every release of the binding through the release thread. Later calls only check the thread."""

    global _installed, _thread
    with _start_lock:
        if not _installed:
            for value in tuple(vars(iroh_ffi).values()):
                if isinstance(value, type) and "__del__" in value.__dict__:
                    _defer_finalizer(value)
            _defer_future_release()
            _installed = True
        if _thread is None or not _thread.is_alive():
            _thread = isolated_thread(_run, name="stackemic-iroh-release")
            _thread.start()
