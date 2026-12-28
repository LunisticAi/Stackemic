"""Starlette adapter implementation."""

from __future__ import annotations

import importlib.util
from typing import Any, cast

from stackemic.adapters.sdk import (
    Adapter,
    AdapterBuildResult,
    AdapterContext,
    FactoryRefreshChange,
    PreparedAdapterRefresh,
    RouteGroupRefresh,
    factory_route_group,
)

from .documentation import create_documentation
from .projection import build_projection
from .response import adapt_response
from .runtime import build_runtime
from .runtime.routes import build_route


def _require_starlette() -> None:
    if importlib.util.find_spec("starlette") is None:
        raise ImportError(
            "Starlette is required for the Starlette adapter. "
            "Install it with: pip install starlette"
        )


class StarletteAdapter(Adapter):
    """Framework transport adapter for Stackemic routes."""

    name = "starlette"
    output_kind = "asgi"

    def build(self, ctx: AdapterContext) -> AdapterBuildResult:
        _require_starlette()
        app = build_runtime(ctx)
        return AdapterBuildResult(
            target=app,
            documentation=create_documentation(ctx, app),
            projection=build_projection(ctx),
        )

    def prepare_response(self, result: Any) -> Any:
        return adapt_response(result)

    def prepare_refresh(
        self, ctx: AdapterContext, change: FactoryRefreshChange
    ) -> PreparedAdapterRefresh:
        app = cast(Any, ctx.bindings.owner_app).outputs[ctx.output_name].target
        group = factory_route_group(app.router.routes, change.factory)
        routes = [
            route
            for spec in change.routes
            if spec.id in change.factory_route_ids
            for route in (build_route(ctx, spec),)
            if route is not None
        ]
        return RouteGroupRefresh(app, group, routes, ctx, build_projection(ctx))
