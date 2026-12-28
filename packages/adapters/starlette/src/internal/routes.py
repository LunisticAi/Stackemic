"""Internal operational route registration for Starlette."""

from __future__ import annotations

from typing import Any

from stackemic.adapters.sdk import RuntimeToolsConfig
from stackemic.adapters.sdk.internal_surface import (
    InternalSurfaceResponse,
    InternalSurfaceService,
    resolve_runtime_tools,
)
from stackemic.core.execution.async_utils import maybe_await

from .response import to_response

try:
    from starlette.routing import Route
except ImportError:  # pragma: no cover - Starlette optional in docs/tests
    Route = None  # type: ignore


def _surface_endpoint(
    service: InternalSurfaceService,
    route: str,
    method_name: str,
    *,
    requires_health: bool = False,
    wrap_errors: bool = False,
) -> Any:
    async def endpoint(request: Any) -> Any:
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
) -> list[Any]:
    if Route is None or internal_surfaces is None:
        return []
    effective = resolve_runtime_tools(
        app_state=app_state,
        runtime_tools=runtime_tools,
        runtime_tools_type=RuntimeToolsConfig,
    )
    if effective is None or not (effective.health or effective.devtools):
        return []

    routes: list[Any] = []
    if effective.health:
        routes.extend(
            [
                Route(
                    "/_stackemic/health",
                    _surface_endpoint(
                        internal_surfaces,
                        "/_stackemic/health",
                        "health",
                        requires_health=True,
                    ),
                    methods=["GET"],
                    name="stackemic_health",
                ),
                Route(
                    "/_stackemic/ready",
                    _surface_endpoint(
                        internal_surfaces,
                        "/_stackemic/ready",
                        "readiness",
                        requires_health=True,
                    ),
                    methods=["GET"],
                    name="stackemic_ready",
                ),
            ]
        )
    if effective.devtools:
        routes.extend(
            [
                Route(
                    "/_stackemic/artifacts",
                    _surface_endpoint(
                        internal_surfaces,
                        "/_stackemic/artifacts",
                        "artifacts",
                        wrap_errors=True,
                    ),
                    methods=["GET"],
                    name="stackemic_runtime_artifacts",
                ),
                Route(
                    "/_stackemic/devtools/view",
                    _surface_endpoint(
                        internal_surfaces,
                        "/_stackemic/devtools/view",
                        "devtools_view",
                        wrap_errors=True,
                    ),
                    methods=["GET"],
                    name="stackemic_runtime_tools_view",
                ),
                Route(
                    "/_stackemic/runtime",
                    _surface_endpoint(
                        internal_surfaces,
                        "/_stackemic/runtime",
                        "runtime_identity",
                        wrap_errors=True,
                    ),
                    methods=["GET"],
                    name="stackemic_runtime_identity",
                ),
            ]
        )
    return routes


__all__ = ["build_internal_routes"]
