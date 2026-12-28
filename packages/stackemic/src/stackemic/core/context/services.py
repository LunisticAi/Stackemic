"""Core registry for runtime-provided endpoint context service accessors."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable


def _missing_accessor(name: str) -> Callable[[], Any]:
    def _raise() -> Any:
        raise RuntimeError(f"No active {name} context service accessor registered.")

    return _raise


@dataclass(frozen=True)
class EndpointContextServiceAccessors:
    events: Callable[[], Any]
    audit: Callable[[], Any]


_accessors = EndpointContextServiceAccessors(
    events=_missing_accessor("events"),
    audit=_missing_accessor("audit"),
)


def register_endpoint_context_service_accessors(
    *,
    events: Callable[[], Any],
    audit: Callable[[], Any],
) -> None:
    global _accessors
    _accessors = EndpointContextServiceAccessors(
        events=events,
        audit=audit,
    )


def get_endpoint_context_service_accessors() -> EndpointContextServiceAccessors:
    return _accessors


__all__ = [
    "EndpointContextServiceAccessors",
    "get_endpoint_context_service_accessors",
    "register_endpoint_context_service_accessors",
]
