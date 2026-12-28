"""FastAPI route registration."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import FastAPI, Request
from fastapi.routing import APIRoute
from stackemic.adapters.sdk import (
    FactoryRouteGroup,
    HandlerWrapperContext,
    TransportInputError,
    apply_handler_wrappers,
    execution_error_result,
    runtime_startup_result,
    transport_input_error_result,
)
from stackemic.adapters.sdk.routes import is_http_route, route_name
from stackemic.adapters.sdk.uploads import UploadCleanup
from stackemic.core.contracts.config import RouteSpec
from stackemic.core.errors import ValidationError
from starlette.middleware.exceptions import ExceptionMiddleware
from starlette.routing import Match, NoMatchFound

from ..projection import apply_route_openapi_metadata
from ..request import adapt_request
from ..response import adapt_response


def _build_endpoint(
    ctx: Any,
    route_spec: RouteSpec,
) -> Callable[[Request], Awaitable[Any]]:
    async def endpoint(request: Request) -> Any:
        unavailable = runtime_startup_result(ctx, route_spec)
        if unavailable is not None:
            return adapt_response(unavailable)
        try:
            execution_request = await adapt_request(request, route_spec, ctx)
        except TransportInputError as exc:
            return adapt_response(transport_input_error_result(exc, route_spec))
        except ValidationError as exc:
            return adapt_response(execution_error_result(exc, route_spec, debug_errors=False))
        result = await ctx.executor.execute(execution_request)
        return adapt_response(result)

    return endpoint


def _request_bridge(
    wrapped: Callable[[Request], Awaitable[Any]],
) -> Callable[[Request], Awaitable[Any]]:
    async def endpoint(request: Request) -> Any:
        return await wrapped(request)

    return endpoint


def build_route(
    ctx: Any, route_spec: RouteSpec, *, app: FastAPI, method: str | None = None
) -> APIRoute | None:
    """Build the native route of one spec, or ``None`` for a spec this adapter does not serve.

    ``method`` replaces the HTTP method of the spec, for the HEAD route of a file download.
    """
    if getattr(route_spec, "http_method", "").upper() == "WEBSOCKET":
        raise NotImplementedError("FastAPIAdapter does not support WebSocket routes.")
    if not is_http_route(route_spec):
        return None

    route_kwargs = apply_route_openapi_metadata(
        {
            "methods": [route_spec.http_method],
            "name": route_name(route_spec),
            "response_model": None,
        },
        ctx,
        route_spec,
    )
    if method is not None:
        route_kwargs["methods"] = [method]
        route_kwargs["name"] = f"{route_kwargs['name']}.{method.lower()}"
        route_kwargs["include_in_schema"] = False
    handler = _build_endpoint(ctx, route_spec)
    bindings_for = getattr(ctx.executor, "bindings_for", None)
    bindings = bindings_for(route_spec) if callable(bindings_for) else ctx.bindings
    wrapped = apply_handler_wrappers(
        handler,
        HandlerWrapperContext(
            route_id=route_spec.id,
            route_path=route_spec.path,
            http_method=route_spec.http_method,
            endpoint_name=route_spec.method_name,
            application_id=str(getattr(route_spec, "application_id", None) or "root"),
            project_key=str(getattr(bindings, "project_key", "") or ""),
        ),
        wrappers=tuple(getattr(bindings, "handler_wrappers", ())),
    )

    route = APIRoute(
        route_spec.path,
        _request_bridge(wrapped),
        dependency_overrides_provider=app,
        **route_kwargs,
    )
    route.app = UploadCleanup(route.app)
    for middleware_class, options in tuple(getattr(bindings, "route_middlewares", ())):
        route.app = middleware_class(route.app, **dict(options))
    handlers = dict(getattr(bindings, "route_exception_handlers", {}) or {})
    if handlers:
        route.app = ExceptionMiddleware(route.app, handlers=handlers)
    return route


def build_spec_routes(ctx: Any, route_spec: RouteSpec, *, app: FastAPI) -> list[APIRoute]:
    """Build the native routes of one spec.

    A GET route that returns a file also answers HEAD, through a second route that the
    OpenAPI document does not list.
    """
    route = build_route(ctx, route_spec, app=app)
    if route is None:
        return []
    routes = [route]
    if route_spec.http_method.upper() == "GET" and bool(getattr(route_spec, "returns_file", False)):
        head = build_route(ctx, route_spec, app=app, method="HEAD")
        if head is not None:
            routes.append(head)
    return routes


def build_routes(ctx: Any, *, app: FastAPI) -> list[Any]:
    refreshable = ctx.refreshable_factory_routes
    owners = {route_id: key for key, ids in refreshable.items() for route_id in ids}
    static: list[Any] = []
    grouped: dict[str, list[Any]] = {key: [] for key in refreshable}
    for route_spec in ctx.routes:
        key = owners.get(route_spec.id)
        (grouped[key] if key is not None else static).extend(
            build_spec_routes(ctx, route_spec, app=app)
        )

    groups = [
        FactoryRouteGroup(key, grouped[key], match=Match, no_match=NoMatchFound)
        for key in sorted(grouped)
    ]
    return [*static, *groups]


__all__ = ["build_route", "build_routes", "build_spec_routes"]
