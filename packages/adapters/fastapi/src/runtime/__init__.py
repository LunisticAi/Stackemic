"""FastAPI runtime construction."""

from __future__ import annotations

from typing import Any

from fastapi.applications import FastAPI
from fastapi.openapi.utils import get_openapi
from stackemic.adapters.sdk import CONTEXT_ATTRIBUTE, flatten_factory_route_groups

from ..internal.routes import build_internal_routes
from .routes import build_routes


def _install_openapi(app: FastAPI) -> None:
    """Serve an OpenAPI document that reads the routes inside Factory route groups."""

    def openapi() -> dict[str, Any]:
        if not app.openapi_schema:
            app.openapi_schema = get_openapi(
                title=app.title,
                version=app.version,
                openapi_version=app.openapi_version,
                summary=app.summary,
                description=app.description,
                terms_of_service=app.terms_of_service,
                contact=app.contact,
                license_info=app.license_info,
                routes=list(flatten_factory_route_groups(app.routes)),
                webhooks=app.webhooks.routes,
                tags=app.openapi_tags,
                servers=app.servers,
                separate_input_output_schemas=app.separate_input_output_schemas,
                external_docs=app.openapi_external_docs,
            )
        schema: dict[str, Any] = app.openapi_schema
        return schema

    app.openapi = openapi  # type: ignore[method-assign]


def build_runtime(ctx: Any) -> FastAPI:
    """Build the FastAPI application for one adapter context."""

    app = FastAPI(lifespan=ctx.lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.router.routes.extend(build_routes(ctx, app=app))
    setattr(app, CONTEXT_ATTRIBUTE, ctx)
    internal_router = build_internal_routes(
        runtime_tools=ctx.runtime_tools,
        internal_surfaces=ctx.internal_surfaces,
    )
    if getattr(internal_router, "routes", None):
        app.include_router(internal_router)
    _install_openapi(app)
    return app


__all__ = ["build_runtime"]
