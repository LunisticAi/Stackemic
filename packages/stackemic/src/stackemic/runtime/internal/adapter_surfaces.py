"""Concrete runtime service for framework-neutral internal surfaces."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from stackemic.adapters.sdk import RuntimeToolsConfig, is_runtime_tools_request_allowed
from stackemic.adapters.sdk.internal_surface import (
    NO_CACHE_HEADERS,
    InternalSurfaceResponse,
    InternalSurfaceService,
    runtime_tools_guard_response,
    stackemic_instance,
)
from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key

from .artifact_surface import (
    runtime_artifacts_surface_response,
    runtime_devtools_view_surface_response,
    runtime_identity_response,
)
from .health import build_health_payload, build_readiness_result


class RuntimeInternalSurfaceService(InternalSurfaceService):
    """Bind runtime-owned internal surfaces to one application instance."""

    def __init__(self, instance: Any) -> None:
        self._instance_ref = instance

    def _instance(self, request: Any) -> Any:
        bound = stackemic_instance(request)
        return bound if bound is not None else self._instance_ref

    def _runtime_tools(self, request: Any) -> RuntimeToolsConfig | None:
        instance = self._instance(request)
        runtime_tools = getattr(instance, "runtime_tools", None)
        return runtime_tools if isinstance(runtime_tools, RuntimeToolsConfig) else None

    def guard(
        self,
        route: str,
        request: Any,
        *,
        requires_health: bool = False,
    ) -> InternalSurfaceResponse | None:
        runtime_tools = self._runtime_tools(request)
        return runtime_tools_guard_response(
            route,
            request,
            runtime_tools,
            is_runtime_tools_request_allowed,
            requires_health=requires_health,
        )

    def health(self, request: Any) -> InternalSurfaceResponse:
        runtime_tools = self._runtime_tools(request)
        if not getattr(runtime_tools, "health", False):
            return InternalSurfaceResponse(
                {"code": "route_not_found", "message": "internal health disabled"},
                status=404,
            )
        return InternalSurfaceResponse(
            build_health_payload(self._instance(request)),
            headers=dict(NO_CACHE_HEADERS),
        )

    async def readiness(self, request: Any) -> InternalSurfaceResponse:
        runtime_tools = self._runtime_tools(request)
        if not getattr(runtime_tools, "health", False):
            return InternalSurfaceResponse(
                {"code": "route_not_found", "message": "internal readiness disabled"},
                status=404,
            )
        payload, status = await build_readiness_result(self._instance(request))
        return InternalSurfaceResponse(payload, status=status, headers=dict(NO_CACHE_HEADERS))

    def artifacts(self, request: Any) -> InternalSurfaceResponse:
        return runtime_artifacts_surface_response(
            request,
            instance_resolver=self._instance,
        )

    def openapi(self, request: Any) -> InternalSurfaceResponse:
        runtime_ref = getattr(self._instance(request), "runtime_project_ref", None)
        project_key = str(getattr(runtime_ref, "key", "") or "").strip()
        if not project_key:
            return self._openapi_unavailable()

        openapi_file = Path(get_project_cache_dir_by_key(project_key)) / "openapi.json"
        try:
            payload = json.loads(openapi_file.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError, UnicodeDecodeError):
            return self._openapi_unavailable()
        if not isinstance(payload, dict):
            return self._openapi_unavailable()
        return InternalSurfaceResponse(payload)

    def runtime_identity(self, request: Any) -> InternalSurfaceResponse:
        return runtime_identity_response(
            request,
            instance_resolver=self._instance,
        )

    @staticmethod
    def _openapi_unavailable() -> InternalSurfaceResponse:
        return InternalSurfaceResponse(
            {
                "error": "swagger_openapi_unavailable",
                "code": "swagger_openapi_unavailable",
            },
            status=503,
        )

    def devtools_view(self, request: Any) -> InternalSurfaceResponse:
        return runtime_devtools_view_surface_response(
            request,
            instance_resolver=self._instance,
        )


__all__ = ["RuntimeInternalSurfaceService"]
