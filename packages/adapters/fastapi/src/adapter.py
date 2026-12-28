"""FastAPI adapter entrypoint."""

from __future__ import annotations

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
from .runtime.routes import build_spec_routes


class FastAPIAdapter(Adapter):
    name = "fastapi"
    output_kind = "asgi"

    def build(self, ctx: AdapterContext) -> AdapterBuildResult:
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
            for route in build_spec_routes(ctx, spec, app=app)
        ]

        def reset_openapi() -> None:
            app.openapi_schema = None

        return RouteGroupRefresh(
            app, group, routes, ctx, build_projection(ctx), after_commit=reset_openapi
        )
