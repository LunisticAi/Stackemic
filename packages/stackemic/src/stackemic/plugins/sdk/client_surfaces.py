from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping


@dataclass(frozen=True)
class ClientSurfaceContext:
    """Final runtime inputs available to a generated client-surface projector."""

    routes: tuple[Any, ...]
    endpoints: Mapping[str, Mapping[str, Any]]


ClientSurfaceSelect = Callable[[Mapping[str, Any], frozenset[str]], Mapping[str, Any] | None]
"""Narrow a projected surface payload to the selected endpoint IDs, or return ``None`` to drop it."""


@dataclass(frozen=True)
class ClientSurfaceContribution:
    """A named, versioned client surface owned by a configured plugin.

    ``select`` narrows the surface for a named client that selects only some endpoints.
    Without it, a named client keeps the surface whole.
    """

    name: str
    version: int
    specs: tuple[object, ...]
    project: Callable[[ClientSurfaceContext, tuple[object, ...]], Mapping[str, object]]
    validate: Callable[[Mapping[str, object], Mapping[str, Mapping[str, Any]]], None]
    select: ClientSurfaceSelect | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name or self.name.strip() != self.name:
            raise ValueError("ClientSurfaceContribution.name must be a non-empty string.")
        if isinstance(self.version, bool) or not isinstance(self.version, int) or self.version <= 0:
            raise ValueError("ClientSurfaceContribution.version must be a positive integer.")
        if not isinstance(self.specs, tuple):
            raise TypeError("ClientSurfaceContribution.specs must be a tuple.")
        if not callable(self.project):
            raise TypeError("ClientSurfaceContribution.project must be callable.")
        if not callable(self.validate):
            raise TypeError("ClientSurfaceContribution.validate must be callable.")
        if self.select is not None and not callable(self.select):
            raise TypeError("ClientSurfaceContribution.select must be callable or None.")


def endpoint_id_for_route(
    route: Any,
    endpoints: Mapping[str, Mapping[str, Any]],
) -> str | None:
    """Return the strict endpoint ID that a route publishes, or ``None``."""
    owner = str(getattr(route, "owner", "") or "").strip()
    method_name = str(getattr(route, "method_name", "") or "").strip()
    candidates = (
        str(getattr(route, "id", "") or "").strip(),
        f"{owner}.{method_name}",
        f"{owner}_{method_name}",
    )
    return next((candidate for candidate in candidates if candidate in endpoints), None)


__all__ = [
    "ClientSurfaceContext",
    "ClientSurfaceContribution",
    "ClientSurfaceSelect",
    "endpoint_id_for_route",
]
