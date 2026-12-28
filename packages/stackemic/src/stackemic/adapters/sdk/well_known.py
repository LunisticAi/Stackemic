"""Metadata that an adapter publishes under ``/.well-known/`` at the root of the origin."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

# (kind, resource path in the application, public resource path) -> ASGI app or None
WellKnownResolver = Callable[[str, str, str], Any]


def register_well_known(instance: Any, resolver: WellKnownResolver) -> None:
    """Add a resolver of well-known metadata to one application."""

    resolvers = getattr(instance, "_well_known_resolvers", None)
    if resolvers is None:
        resolvers = instance._well_known_resolvers = []
    resolvers.append(resolver)


__all__ = ["WellKnownResolver", "register_well_known"]
