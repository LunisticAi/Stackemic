"""Core-neutral ownership contract for managed authored commits."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator, Protocol


class ManagedCommitController(Protocol):
    """Minimal runtime contract needed by the Session commit proxy."""

    @property
    def db(self) -> Any: ...

    def can_commit_explicitly(self, *, nested: bool) -> bool: ...

    def commit_explicitly(self, *, nested: bool) -> Any: ...

    async def commit_explicitly_async(self, *, nested: bool) -> Any: ...


_CURRENT_MANAGED_COMMIT_CONTROLLER: ContextVar[ManagedCommitController | None] = ContextVar(
    "stackemic_managed_commit_controller",
    default=None,
)


def current_managed_commit_controller() -> ManagedCommitController | None:
    """Return the controller installed for the current execution context."""
    return _CURRENT_MANAGED_COMMIT_CONTROLLER.get()


@contextmanager
def use_managed_commit_controller(
    controller: ManagedCommitController,
) -> Iterator[None]:
    """Install a managed commit controller for the current execution context."""
    token = _CURRENT_MANAGED_COMMIT_CONTROLLER.set(controller)
    try:
        yield
    finally:
        _CURRENT_MANAGED_COMMIT_CONTROLLER.reset(token)


__all__ = [
    "ManagedCommitController",
    "current_managed_commit_controller",
    "use_managed_commit_controller",
]
