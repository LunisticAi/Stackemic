"""FastAPI route metadata and topology projection."""

from __future__ import annotations

from typing import Any

from stackemic.adapters.sdk import AdapterContext, AdapterProjection, build_http_projection
from stackemic.adapters.sdk.routes import route_description, route_name, route_tags


def operation_id_for_route(route_spec: Any) -> str:
    candidate = getattr(route_spec, "route_name", None)
    if not callable(candidate):
        candidate = route_name(route_spec)
    else:
        candidate = candidate(route_spec)
    return str(candidate).replace(":", "_").replace(".", "_")


def description_for_route(ctx: Any, route_spec: Any) -> str | None:
    del ctx
    return route_description(route_spec)


def tags_for_route(ctx: Any, route_spec: Any) -> list[str]:
    del ctx
    return list(route_tags(route_spec))


def apply_route_openapi_metadata(
    route_kwargs: dict[str, Any], ctx: Any, route_spec: Any
) -> dict[str, Any]:
    metadata = dict(route_kwargs)
    metadata["operation_id"] = operation_id_for_route(route_spec)
    description = description_for_route(ctx, route_spec)
    if description is not None:
        metadata["description"] = description
    tags = tags_for_route(ctx, route_spec)
    if tags:
        metadata["tags"] = tags
    return metadata


def build_projection(ctx: AdapterContext) -> AdapterProjection:
    """Build exposure for routes supported by FastAPI."""

    projection = build_http_projection(ctx)
    return AdapterProjection(
        routes=tuple(route for route in projection.routes if route.transport != "websocket")
    )


__all__ = [
    "apply_route_openapi_metadata",
    "build_projection",
    "description_for_route",
    "operation_id_for_route",
    "tags_for_route",
]
