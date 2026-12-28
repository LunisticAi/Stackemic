"""Runtime dependency wiring for transport-neutral internal artifact surfaces."""

from __future__ import annotations

import logging
import os
from typing import Any

from stackemic.adapters.sdk.internal_surface import (
    InternalSurfaceResponse,
    RuntimeIdentityDependencies,
    runtime_identity_surface_response,
    stackemic_instance,
)
from stackemic.adapters.sdk.internal_surface import (
    ensure_runtime_registration as ensure_runtime_registration_with_dependencies,
)
from stackemic.adapters.sdk.internal_surface.artifacts import (
    ArtifactDependencies,
    artifacts_surface_response,
    devtools_view_surface_response,
)
from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key
from stackemic.runtime.codegen.catalog.runtime_registry import (
    build_runtime_instance_id,
    load_runtime_instance,
    register_runtime_instance,
    touch_runtime_instance,
    validate_loopback_origin,
)
from stackemic.runtime.http.request_logging import (
    build_error_event,
    log_error_event,
    set_request_failure_code,
)
from stackemic.runtime.internal.identity import process_listens_on_origin
from stackemic.runtime.internal.installed_runtime import installed_runtime_origin

logger = logging.getLogger(__name__)


def _identity_dependencies() -> RuntimeIdentityDependencies:
    return RuntimeIdentityDependencies(
        getpid=os.getpid,
        build_runtime_instance_id=build_runtime_instance_id,
        load_runtime_instance=load_runtime_instance,
        touch_runtime_instance=touch_runtime_instance,
        write_runtime_instance=register_runtime_instance,
        validate_loopback_origin=validate_loopback_origin,
        listens_on_origin=process_listens_on_origin,
        installed_runtime_origin=installed_runtime_origin,
    )


def ensure_runtime_registration(
    request: Any,
    *,
    instance_resolver: Any = stackemic_instance,
) -> bool:
    return ensure_runtime_registration_with_dependencies(
        request,
        _identity_dependencies(),
        instance_resolver=instance_resolver,
    )


def runtime_identity_response(
    request: Any,
    *,
    instance_resolver: Any = stackemic_instance,
) -> InternalSurfaceResponse:
    return runtime_identity_surface_response(
        request,
        _identity_dependencies(),
        instance_resolver=instance_resolver,
    )


def _emit_internal_failure(
    request: Any,
    code_or_failure: str,
    exc: Exception | None = None,
    *,
    instance_resolver: Any = stackemic_instance,
) -> None:
    set_request_failure_code(request, code_or_failure)
    runtime_instance = instance_resolver(request)
    instrumentor = getattr(runtime_instance, "_telemetry_instrumentor", None)
    recorder = getattr(instrumentor, "record_internal_surface_failure", None)
    if callable(recorder):
        recorder(code_or_failure)
    runtime_ref = getattr(runtime_instance, "runtime_project_ref", None)
    event = build_error_event(
        request=request,
        route_spec=None,
        failure_code=code_or_failure,
        status_code=500,
        phase="internal_surface",
        exc=exc,
    )
    event["runtime_key"] = str(getattr(runtime_ref, "key", "") or "")
    event["runtime_origin"] = str(getattr(runtime_instance, "runtime_origin", "") or "")
    log_error_event(logger, event, exc=exc)


def _refresh_handler(runtime_instance: Any) -> Any:
    from . import devtools

    return devtools.refresh_runtime_artifacts(runtime_instance)


def _load_devtools_view(project_key: str) -> tuple[Any, Any]:
    from stackemic.runtime.devtools.devtools_view_cache import load_cached_devtools_view

    return load_cached_devtools_view(project_key)


def _build_dependencies(*, instance_resolver: Any = stackemic_instance) -> ArtifactDependencies:
    return ArtifactDependencies(
        ensure_runtime_registration=ensure_runtime_registration,
        stackemic_instance=instance_resolver,
        get_project_cache_dir_by_key=get_project_cache_dir_by_key,
        build_runtime_instance_id=build_runtime_instance_id,
        touch_runtime_instance=touch_runtime_instance,
        getpid=os.getpid,
        is_runtime_cache_disabled=lambda: (
            os.getenv("STACKEMIC_RUNTIME_CACHE_DISABLE", "").strip() == "1"
        ),
        force_refresh_handler=_refresh_handler,
        emit_internal_failure=lambda request, code, exc: _emit_internal_failure(
            request,
            code,
            exc,
            instance_resolver=instance_resolver,
        ),
        load_devtools_view_handler=_load_devtools_view,
    )


def runtime_artifacts_surface_response(
    request: Any,
    *,
    instance_resolver: Any = stackemic_instance,
) -> InternalSurfaceResponse:
    return artifacts_surface_response(
        request,
        _build_dependencies(instance_resolver=instance_resolver),
    )


def runtime_devtools_view_surface_response(
    request: Any,
    *,
    instance_resolver: Any = stackemic_instance,
) -> InternalSurfaceResponse:
    return devtools_view_surface_response(
        request,
        _build_dependencies(instance_resolver=instance_resolver),
    )


__all__ = [
    "ensure_runtime_registration",
    "runtime_artifacts_surface_response",
    "runtime_devtools_view_surface_response",
    "runtime_identity_response",
]
