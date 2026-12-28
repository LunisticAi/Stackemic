"""Internal operational route registration for FastAPI."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from stackemic.adapters.sdk import RuntimeToolsConfig
from stackemic.adapters.sdk.internal_surface import (
    InternalSurfaceResponse,
    InternalSurfaceService,
    resolve_runtime_tools,
)
from stackemic.core.execution.async_utils import maybe_await

from .response import to_response


def _surface_endpoint(
    service: InternalSurfaceService,
    route: str,
    method_name: str,
    *,
    requires_health: bool = False,
    wrap_errors: bool = False,
) -> Any:
    async def endpoint(request: Request) -> Any:
        blocked = service.guard(route, request, requires_health=requires_health)
        if blocked is not None:
            return to_response(blocked, wrap_error=True)
        result = await maybe_await(getattr(service, method_name)(request))
        if not isinstance(result, InternalSurfaceResponse):
            raise TypeError(f"internal surface {method_name} must return InternalSurfaceResponse")
        return to_response(result, wrap_error=wrap_errors)

    return endpoint


def build_internal_routes(
    *,
    internal_surfaces: InternalSurfaceService | None = None,
    app_state: Any | None = None,
    runtime_tools: RuntimeToolsConfig | None = None,
) -> APIRouter:
    router = APIRouter()
    if internal_surfaces is None:
        return router
    effective = resolve_runtime_tools(
        app_state=app_state,
        runtime_tools=runtime_tools,
        runtime_tools_type=RuntimeToolsConfig,
    )
    if effective is None or not (effective.health or effective.devtools):
        return router

    if effective.health:
        router.add_api_route(
            "/_stackemic/health",
            _surface_endpoint(
                internal_surfaces,
                "/_stackemic/health",
                "health",
                requires_health=True,
            ),
            methods=["GET"],
            name="stackemic_health",
        )
        router.add_api_route(
            "/_stackemic/ready",
            _surface_endpoint(
                internal_surfaces,
                "/_stackemic/ready",
                "readiness",
                requires_health=True,
            ),
            methods=["GET"],
            name="stackemic_ready",
        )
    if effective.devtools:
        router.add_api_route(
            "/_stackemic/artifacts",
            _surface_endpoint(
                internal_surfaces,
                "/_stackemic/artifacts",
                "artifacts",
                wrap_errors=True,
            ),
            methods=["GET"],
            name="stackemic_runtime_artifacts",
        )
        router.add_api_route(
            "/_stackemic/devtools/view",
            _surface_endpoint(
                internal_surfaces,
                "/_stackemic/devtools/view",
                "devtools_view",
                wrap_errors=True,
            ),
            methods=["GET"],
            name="stackemic_runtime_tools_view",
        )
        router.add_api_route(
            "/_stackemic/runtime",
            _surface_endpoint(
                internal_surfaces,
                "/_stackemic/runtime",
                "runtime_identity",
                wrap_errors=True,
            ),
            methods=["GET"],
            name="stackemic_runtime_identity",
        )
    return router


__all__ = ["build_internal_routes"]
