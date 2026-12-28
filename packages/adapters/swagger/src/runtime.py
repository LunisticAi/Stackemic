"""Swagger Starlette runtime construction."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from stackemic.adapters.sdk.internal_surface import InternalSurfaceResponse
from stackemic.core.execution.async_utils import maybe_await

from .config import SwaggerAdapterConfig
from .html import content_security_policy, render_swagger_html
from .openapi import openapi_payload_from_artifacts

try:  # pragma: no cover - optional dependency in runtime tests
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import HTMLResponse, JSONResponse, Response
    from starlette.routing import Route
    from starlette.staticfiles import StaticFiles
except Exception:  # pragma: no cover
    HTMLResponse = None  # type: ignore
    JSONResponse = None  # type: ignore
    Route = None  # type: ignore
    Starlette = None  # type: ignore
    StaticFiles = None  # type: ignore
    Request = None  # type: ignore
    Response = None  # type: ignore


def _surface_response(result: InternalSurfaceResponse, *, wrap_error: bool = False) -> Any:
    payload: Any = result.payload
    if wrap_error and result.status >= 400 and result.status != 304:
        payload = {"detail": payload}
    return JSONResponse(payload, status_code=result.status, headers=result.headers)


def _require_surface_response(result: Any, method_name: str) -> InternalSurfaceResponse:
    if not isinstance(result, InternalSurfaceResponse):
        raise TypeError(f"internal surface {method_name} must return InternalSurfaceResponse")
    return result


def _guarded_endpoint(ctx: Any, route: str, handler: Any) -> Any:
    async def endpoint(request: Request) -> Any:
        blocked = ctx.internal_surfaces.guard(route, request)
        if blocked is not None:
            return _surface_response(
                _require_surface_response(blocked, "guard"),
                wrap_error=True,
            )
        return await maybe_await(handler(request))

    return endpoint


def build_swagger_runtime(ctx: Any, config: SwaggerAdapterConfig) -> Any:
    """Build the mounted Swagger Starlette application."""

    if (
        Starlette is None
        or Route is None
        or StaticFiles is None
        or HTMLResponse is None
        or JSONResponse is None
        or Request is None
        or Response is None
    ):
        raise RuntimeError("Starlette is required to build the Swagger adapter.")

    content_security_policy(config.target_base_url)  # Refuse an invalid address at startup.
    base = config.mount_path.rstrip("/")
    openapi_route = f"{base}/openapi.json"
    route_title = config.title or f"{ctx.app_name} API"
    assets_dir = Path(__file__).resolve().parent / "assets"
    static_files = StaticFiles(directory=str(assets_dir), check_dir=False)

    async def dashboard_endpoint(_request: Request) -> Response:
        return HTMLResponse(
            render_swagger_html(route_title),
            headers={
                "Content-Security-Policy": content_security_policy(
                    config.target_base_url or getattr(ctx, "runtime_origin", None)
                )
            },
        )

    async def openapi_endpoint(request: Request) -> Response:
        result = _require_surface_response(
            await maybe_await(ctx.internal_surfaces.openapi(request)), "openapi"
        )
        if result.status >= 400:
            payload = dict(result.payload)
            payload.setdefault("route", openapi_route)
            return JSONResponse(payload, status_code=result.status, headers=result.headers)
        try:
            payload = openapi_payload_from_artifacts(
                result.payload,
                target_base_url=config.target_base_url,
                runtime_origin=getattr(ctx, "runtime_origin", None),
            )
        except (KeyError, TypeError):
            return JSONResponse(
                {
                    "error": "swagger_openapi_unavailable",
                    "code": "swagger_openapi_unavailable",
                    "route": openapi_route,
                },
                status_code=503,
            )
        return JSONResponse(payload, status_code=result.status, headers=result.headers)

    async def assets_endpoint(request: Request) -> Response:
        path = str(request.path_params.get("path", "") or "").strip("/")
        response = await static_files.get_response(path, request.scope)
        if response is None:
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        return response

    return Starlette(
        routes=[
            Route("/", _guarded_endpoint(ctx, f"{base}/", dashboard_endpoint)),
            Route("/openapi.json", _guarded_endpoint(ctx, openapi_route, openapi_endpoint)),
            Route(
                "/assets/{path:path}",
                _guarded_endpoint(ctx, f"{base}/assets/{{path:path}}", assets_endpoint),
                methods=["GET"],
            ),
        ]
    )


__all__ = ["build_swagger_runtime"]
