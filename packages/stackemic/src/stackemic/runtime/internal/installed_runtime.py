"""The internal address of the installed runtime that this process runs.

The service entry point binds this address before it loads a server, and keeps it for the
life of the process. Public listeners are only leased, and an application can open ports of
its own, so the listening ports of the process do not identify it. It is separate from
``runtime_origin`` and ``STACKEMIC_DEVTOOLS_ORIGIN``: adapter documents and the startup
report publish those, and this address is private to the machine's tools.
"""

from __future__ import annotations

from typing import Any

_origin: str | None = None
_applications: list[Any] = []


def bind_installed_runtime(origin: str) -> None:
    global _origin
    _origin = origin


def installed_runtime_origin() -> str | None:
    """The internal address, or ``None`` when this process runs no installed runtime."""

    return _origin


def add_started_application(instance: Any) -> None:
    """Add an application that started in this runtime, for the registration that follows."""

    _applications.append(instance)


def started_applications() -> tuple[Any, ...]:
    return tuple(_applications)


def release_installed_runtime() -> None:
    global _origin
    _origin = None
    _applications.clear()


__all__ = [
    "add_started_application",
    "bind_installed_runtime",
    "installed_runtime_origin",
    "release_installed_runtime",
    "started_applications",
]
