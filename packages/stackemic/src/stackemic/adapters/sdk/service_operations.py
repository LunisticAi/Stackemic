"""The channel from a CLI worker process to the runtime service that started it."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

ServiceOperations = Callable[[Any], Any]

_SERVICE_OPERATIONS: ContextVar[ServiceOperations | None] = ContextVar(
    "stackemic_service_operations",
    default=None,
)


@contextmanager
def bind_service_operations(run: ServiceOperations) -> Iterator[None]:
    """Let adapter code in this context ask the runtime service to run an operation."""

    token = _SERVICE_OPERATIONS.set(run)
    try:
        yield
    finally:
        _SERVICE_OPERATIONS.reset(token)


def service_operations() -> ServiceOperations | None:
    """Return the blocking call that runs one operation in the runtime service.

    Only a CLI worker process has one. ``None`` means that no runtime service
    waits for this process, for example when a developer runs a CLI directly.
    """

    return _SERVICE_OPERATIONS.get()


__all__ = ["ServiceOperations", "bind_service_operations", "service_operations"]
