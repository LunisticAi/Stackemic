"""Starlette route construction."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from stackemic.adapters.sdk import (
    AdapterContext,
    FactoryRouteGroup,
    HandlerWrapperContext,
    TransportInputError,
    apply_handler_wrappers,
    execution_error_result,
    runtime_startup_result,
    transport_input_error_result,
)
from stackemic.adapters.sdk.routes import is_http_route, is_websocket_route, route_name
from stackemic.adapters.sdk.uploads import UploadCleanup
from stackemic.core.contracts.config import RouteSpec
from stackemic.core.errors import ValidationError

from ..internal.routes import build_internal_routes
from ..request import adapt_request
from ..response import adapt_response
from .websocket import create_websocket_handler

try:
    from starlette.middleware.exceptions import ExceptionMiddleware
    from starlette.routing import Match, NoMatchFound, Route, WebSocketRoute
except ImportError:  # pragma: no cover
    ExceptionMiddleware = None  # type: ignore
    Match = None  # type: ignore
    NoMatchFound = None  # type: ignore
    Route = None  # type: ignore
    WebSocketRoute = None  # type: ignore


def build_route(ctx: AdapterContext, route_spec: RouteSpec) -> Any | None:
    """Build the native route of one spec, or ``None`` for a spec this adapter does not serve."""
    if is_websocket_route(route_spec):
        if WebSocketRoute is None:
            return None
        route = WebSocketRoute(
            route_spec.path,
            _build_websocket_handler(route_spec, ctx),
            name=route_name(route_spec),
        )
        _apply_route_middlewares(route, ctx, route_spec)
        return route

    if not is_http_route(route_spec):
        return None

    handler = _build_http_handler(route_spec, ctx)
    route = Route(
        route_spec.path,
        _apply_handler_wrappers(handler, ctx, route_spec),
        methods=[route_spec.http_method],
        name=route_name(route_spec),
    )
    route.app = UploadCleanup(route.app)
    _apply_route_middlewares(route, ctx, route_spec)
    return route


def build_routes(ctx: AdapterContext) -> list[Any]:
    if Route is None:
        return []

    refreshable = ctx.refreshable_factory_routes
    owners = {route_id: key for key, ids in refreshable.items() for route_id in ids}
    static: list[Any] = []
    grouped: dict[str, list[Any]] = {key: [] for key in refreshable}
    for route_spec in ctx.routes:
        route = build_route(ctx, route_spec)
        if route is None:
            continue
        key = owners.get(route_spec.id)
        (grouped[key] if key is not None else static).append(route)

    groups = [
        FactoryRouteGroup(key, grouped[key], match=Match, no_match=NoMatchFound)
        for key in sorted(grouped)
    ]
    internal_routes = _build_internal_routes(ctx) if _has_internal_routes(ctx) else []
    return [*static, *groups, *internal_routes]


def _build_http_handler(
    route_spec: RouteSpec,
    ctx: AdapterContext,
) -> Callable[[Any], Awaitable[Any]]:
    async def handler(request: Any) -> Any:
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

    return handler


def _build_websocket_handler(
    route_spec: RouteSpec,
    ctx: AdapterContext,
) -> Callable[[Any], Awaitable[None]]:
    return create_websocket_handler(route_spec, ctx)


def _apply_handler_wrappers(handler: Any, ctx: AdapterContext, route_spec: Any) -> Any:
    bindings_for = getattr(ctx.executor, "bindings_for", None)
    bindings = bindings_for(route_spec) if callable(bindings_for) else ctx.bindings
    wrappers = tuple(getattr(bindings, "handler_wrappers", ()))
    if not wrappers:
        return handler

    context = HandlerWrapperContext(
        route_id=route_spec.id,
        route_path=route_spec.path,
        http_method=route_spec.http_method,
        endpoint_name=route_spec.method_name,
        application_id=str(getattr(route_spec, "application_id", None) or "root"),
        project_key=str(getattr(bindings, "project_key", "") or ""),
    )
    return apply_handler_wrappers(handler, context, wrappers=list(wrappers))


def _apply_route_middlewares(route: Any, ctx: AdapterContext, route_spec: Any) -> None:
    bindings_for = getattr(ctx.executor, "bindings_for", None)
    bindings = bindings_for(route_spec) if callable(bindings_for) else ctx.bindings
    for middleware_class, options in tuple(getattr(bindings, "route_middlewares", ())):
        route.app = middleware_class(route.app, **dict(options))
    handlers = dict(getattr(bindings, "route_exception_handlers", {}) or {})
    if handlers and ExceptionMiddleware is not None:
        route.app = ExceptionMiddleware(route.app, handlers=handlers)


def _has_internal_routes(ctx: AdapterContext) -> bool:
    config = getattr(ctx, "runtime_tools", None)
    return bool(
        config is not None
        and (getattr(config, "health", False) or getattr(config, "devtools", False))
    )


def _build_internal_routes(ctx: AdapterContext) -> list[Any]:
    if not getattr(ctx, "runtime_tools", None):
        return []
    return build_internal_routes(
        runtime_tools=ctx.runtime_tools,
        internal_surfaces=ctx.internal_surfaces,
    )


__all__ = ["build_route", "build_routes"]
