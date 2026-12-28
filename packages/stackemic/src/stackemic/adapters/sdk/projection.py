"""Immutable adapter projections produced together with adapter builds."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .context import AdapterContext
from .documentation import adapter_documentation_id
from .exposure import AdapterRouteExposure
from .routes import (
    is_http_route,
    is_websocket_route,
    route_description,
    route_name,
    route_tags,
)


@dataclass(frozen=True)
class AdapterProjection:
    """Route exposure data emitted by one adapter build."""

    routes: tuple[AdapterRouteExposure, ...] = ()


def validate_adapter_projection(value: Any) -> AdapterProjection:
    """Validate a projection at the adapter build boundary."""

    if not isinstance(value, AdapterProjection):
        raise TypeError("Adapter build projection must be an AdapterProjection.")
    if not isinstance(value.routes, tuple):
        raise TypeError("Adapter projection routes must be a tuple.")
    if any(not isinstance(item, AdapterRouteExposure) for item in value.routes):
        raise TypeError("Adapter projection routes must contain AdapterRouteExposure values.")
    return value


def build_http_projection(
    ctx: AdapterContext,
) -> AdapterProjection:
    """Build shared HTTP route exposure data."""

    exposures: list[AdapterRouteExposure] = []
    for route_spec in ctx.routes:
        websocket = is_websocket_route(route_spec)
        method = str(getattr(route_spec, "http_method", "") or "").upper()
        path = str(getattr(route_spec, "path", "") or "")
        route_id = str(getattr(route_spec, "id", "") or "")
        entity_kind = "websocket.channel" if websocket else "http.operation"
        native_identity = path if websocket else f"{method} {path}"
        metadata = route_spec.to_dict() if hasattr(route_spec, "to_dict") else {}
        visible = websocket or is_http_route(route_spec)
        if visible:
            metadata["documentation_entity_id"] = adapter_documentation_id(
                ctx.output_name, "default", entity_kind, native_identity
            )
        exposures.append(
            AdapterRouteExposure(
                route_id=route_id,
                output_name=ctx.output_name,
                adapter_name=ctx.adapter_name,
                surface_name="default",
                transport="websocket" if websocket else "http",
                visible=visible,
                kind="websocket" if websocket else "route",
                name=route_name(route_spec),
                tags=route_tags(route_spec),
                description=route_description(route_spec),
                metadata=metadata,
            )
        )
    return AdapterProjection(routes=tuple(exposures))


__all__ = ["AdapterProjection", "build_http_projection", "validate_adapter_projection"]
