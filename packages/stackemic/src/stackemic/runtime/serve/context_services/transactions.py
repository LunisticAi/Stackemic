from __future__ import annotations

import inspect
from typing import Any, Callable


class TransactionCallbacks:
    """FIFO callbacks for the next managed commit boundary."""

    def __init__(self) -> None:
        self._callbacks: list[tuple[Callable[..., Any], tuple[Any, ...], dict[str, Any]]] = []
        self._state = "open"

    def before_commit(
        self,
        callback: Callable[..., Any],
        *args: Any,
        **kwargs: Any,
    ) -> None:
        if self._state != "open":
            raise RuntimeError("transaction callbacks cannot be added during finalization")
        if not callable(callback):
            raise TypeError("before_commit callback must be callable")
        self._callbacks.append((callback, args, kwargs))

    async def run(self) -> None:
        if self._state != "open":
            raise RuntimeError("transaction callbacks are already finalizing")
        self._state = "running"
        try:
            for callback, args, kwargs in self._callbacks:
                if inspect.iscoroutinefunction(callback):
                    await callback(*args, **kwargs)
                    continue
                result = callback(*args, **kwargs)
                if inspect.isawaitable(result):
                    await result
        except BaseException:
            self._state = "closed"
            raise
        else:
            self._state = "open"
        finally:
            self._callbacks.clear()

    def run_sync(self) -> None:
        if self._state != "open":
            raise RuntimeError("transaction callbacks are already finalizing")
        self._state = "running"
        try:
            for callback, args, kwargs in self._callbacks:
                if inspect.iscoroutinefunction(callback):
                    raise RuntimeError("async transaction callbacks require an awaited commit")
                result = callback(*args, **kwargs)
                if inspect.isawaitable(result):
                    close = getattr(result, "close", None)
                    if callable(close):
                        close()
                    raise RuntimeError("async transaction callbacks require an awaited commit")
        except BaseException:
            self._state = "closed"
            raise
        else:
            self._state = "open"
        finally:
            self._callbacks.clear()

    @property
    def requires_async(self) -> bool:
        return any(inspect.iscoroutinefunction(callback) for callback, _, _ in self._callbacks)

    def discard(self) -> None:
        self._callbacks.clear()
        self._state = "closed"

    def __len__(self) -> int:
        return len(self._callbacks)


__all__ = ["TransactionCallbacks"]
