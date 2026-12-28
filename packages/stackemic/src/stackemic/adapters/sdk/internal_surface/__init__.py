"""Framework-neutral helpers for Stackemic internal adapter surfaces."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from stackemic.core.execution.async_utils import maybe_await

from .service import InternalSurfaceResponse, InternalSurfaceService

NO_CACHE_HEADERS = {"Cache-Control": "no-store, max-age=0"}


@dataclass(frozen=True)
class RuntimeIdentityDependencies:
    getpid: Callable[[], int]
    build_runtime_instance_id: Callable[[str, int], str]
    load_runtime_instance: Callable[..., Any]
    touch_runtime_instance: Callable[..., Any]
    write_runtime_instance: Callable[..., Any]
    validate_loopback_origin: Callable[[str], str | None]
    listens_on_origin: Callable[[str], bool]
    installed_runtime_origin: Callable[[], str | None]


def json_error_body(detail: dict[str, Any]) -> dict[str, Any]:
    return {"detail": detail}


def stackemic_instance(request: Any) -> Any:
    return getattr(
        getattr(getattr(request, "app", None), "state", None), "stackemic_instance", None
    )


def resolve_runtime_tools(
    *,
    app_state: Any | None = None,
    runtime_tools: Any | None = None,
    runtime_tools_type: type[Any] | None = None,
) -> Any | None:
    if runtime_tools_type is None or isinstance(runtime_tools, runtime_tools_type):
        if runtime_tools is not None:
            return runtime_tools
    if app_state is None:
        return None
    state_config = getattr(app_state, "runtime_tools", None)
    if runtime_tools_type is None or isinstance(state_config, runtime_tools_type):
        return state_config
    return None


def runtime_tools_guard_response(
    route: str,
    request: Any,
    runtime_tools: Any,
    is_request_allowed: Callable[[Any, Any], bool],
    *,
    requires_health: bool = False,
) -> InternalSurfaceResponse | None:
    enabled = (
        getattr(runtime_tools, "health", False)
        if requires_health
        else getattr(runtime_tools, "devtools", False)
    )
    if not enabled:
        return InternalSurfaceResponse(
            {"error": "runtime_tools_disabled", "route": route},
            status=404,
        )
    if not is_request_allowed(runtime_tools, request):
        return InternalSurfaceResponse(
            {"error": "runtime_tools_access_denied", "route": route},
            status=403,
        )
    return None


async def call_guarded_internal_handler(
    route: str,
    request: Any,
    runtime_tools: Any,
    handler: Any,
    is_request_allowed: Callable[[Any, Any], bool],
    *,
    requires_health: bool = False,
) -> Any:
    blocked = runtime_tools_guard_response(
        route,
        request,
        runtime_tools,
        is_request_allowed,
        requires_health=requires_health,
    )
    if blocked is not None:
        return blocked
    return await maybe_await(handler(request))


def health_surface_response(
    request: Any,
    runtime_tools: Any,
    build_health_payload: Callable[[Any], dict[str, Any]],
) -> InternalSurfaceResponse:
    if not getattr(runtime_tools, "health", False):
        return InternalSurfaceResponse(
            {"code": "route_not_found", "message": "internal health disabled"},
            status=404,
        )
    return InternalSurfaceResponse(
        build_health_payload(stackemic_instance(request)),
        status=200,
        headers=dict(NO_CACHE_HEADERS),
    )


async def readiness_surface_response(
    request: Any,
    runtime_tools: Any,
    build_readiness_result: Callable[[Any], Awaitable[tuple[dict[str, Any], int]]],
) -> InternalSurfaceResponse:
    if not getattr(runtime_tools, "health", False):
        return InternalSurfaceResponse(
            {"code": "route_not_found", "message": "internal readiness disabled"},
            status=404,
        )
    payload, status = await build_readiness_result(stackemic_instance(request))
    return InternalSurfaceResponse(payload, status=status, headers=dict(NO_CACHE_HEADERS))


def is_probe_request(request: Any) -> bool:
    query_params = getattr(request, "query_params", None)
    if query_params is None:
        return False
    try:
        raw = query_params.get("probe")
    except (AttributeError, TypeError, KeyError):
        return False
    return str(raw or "").strip().lower() in {"1", "true", "yes", "on"}


def request_loopback_origin(
    request: Any,
    validate_loopback_origin: Callable[[str], str | None],
) -> str | None:
    try:
        base_url = str(getattr(request, "base_url", "") or "").rstrip("/")
    except (TypeError, AttributeError):
        base_url = ""
    if base_url:
        validated = validate_loopback_origin(base_url)
        if validated is not None:
            return validated

    headers = getattr(request, "headers", None)
    host: str | None = None
    if headers is not None:
        try:
            host = headers.get("host")
        except (AttributeError, TypeError, KeyError):
            host = None
    scheme = getattr(getattr(request, "url", None), "scheme", "http") or "http"
    if isinstance(host, str) and host.strip():
        return validate_loopback_origin(f"{scheme}://{host.strip()}")
    return None


def ensure_runtime_registration(
    request: Any,
    deps: RuntimeIdentityDependencies,
    *,
    instance_resolver: Callable[[Any], Any] = stackemic_instance,
) -> bool:
    runtime_instance = instance_resolver(request)
    probe_request = is_probe_request(request)
    runtime_ref = getattr(runtime_instance, "runtime_project_ref", None)
    if runtime_ref is None or not getattr(runtime_ref, "key", None):
        return False

    pid = deps.getpid()
    project_key = str(runtime_ref.key)
    instance_id = deps.build_runtime_instance_id(project_key, pid)
    existing = deps.load_runtime_instance(project_key=project_key, instance_id=instance_id)
    if (
        isinstance(existing, dict)
        and existing.get("project_key") == project_key
        and existing.get("instance_id") == instance_id
        and existing.get("pid") == pid
    ):
        if not probe_request:
            deps.touch_runtime_instance(project_key=project_key, instance_id=instance_id, pid=pid)
        return True

    # A request can arrive through a leased public listener, so its own origin is only
    # the address of a process that no installed runtime owns.
    origin = deps.installed_runtime_origin() or request_loopback_origin(
        request, deps.validate_loopback_origin
    )
    if origin is None or not deps.listens_on_origin(origin):
        return False

    try:
        deps.write_runtime_instance(
            project_key=project_key,
            app_name=str(getattr(runtime_instance, "name", "") or "app"),
            project_root=str(getattr(runtime_ref, "project_root", "")),
            origin=origin,
            pid=pid,
            db_url=str(getattr(runtime_instance, "database_url", "") or "").strip() or None,
        )
        return True
    except (RuntimeError, ValueError, TypeError, OSError):
        return False


def runtime_identity_surface_response(
    request: Any,
    deps: RuntimeIdentityDependencies,
    *,
    instance_resolver: Callable[[Any], Any] = stackemic_instance,
) -> InternalSurfaceResponse:
    runtime_instance = instance_resolver(request)
    probe_request = is_probe_request(request)
    runtime_ref = getattr(runtime_instance, "runtime_project_ref", None)
    if runtime_ref is None or not getattr(runtime_ref, "key", None):
        return InternalSurfaceResponse({"error": "runtime registration unavailable"}, status=503)

    ensure_runtime_registration(request, deps, instance_resolver=instance_resolver)
    pid = deps.getpid()
    project_key = str(runtime_ref.key)
    instance_id = deps.build_runtime_instance_id(project_key, pid)
    record = deps.load_runtime_instance(project_key=project_key, instance_id=instance_id)
    if not isinstance(record, dict):
        return InternalSurfaceResponse({"error": "runtime registration unavailable"}, status=503)
    if record.get("project_key") != project_key or record.get("instance_id") != instance_id:
        return InternalSurfaceResponse({"error": "runtime registration unavailable"}, status=503)
    if record.get("pid") != pid:
        return InternalSurfaceResponse({"error": "runtime registration unavailable"}, status=503)
    touched = None
    if not probe_request:
        touched = deps.touch_runtime_instance(
            project_key=project_key,
            instance_id=instance_id,
            pid=pid,
        )
    if isinstance(touched, dict):
        record = touched

    return InternalSurfaceResponse(
        {
            "version": 1,
            "instance_id": record.get("instance_id"),
            "project_key": record.get("project_key"),
            "app_name": record.get("app_name") or getattr(runtime_instance, "name", None),
            "pid": record.get("pid"),
            "last_seen_at": record.get("last_seen_at"),
            "artifacts_etag": record.get("artifacts_etag"),
            "artifacts_updated_at": record.get("artifacts_updated_at"),
        },
        status=200,
        headers=dict(NO_CACHE_HEADERS),
    )


__all__ = [
    "InternalSurfaceResponse",
    "InternalSurfaceService",
    "NO_CACHE_HEADERS",
    "RuntimeIdentityDependencies",
    "call_guarded_internal_handler",
    "ensure_runtime_registration",
    "health_surface_response",
    "is_probe_request",
    "json_error_body",
    "readiness_surface_response",
    "request_loopback_origin",
    "resolve_runtime_tools",
    "runtime_identity_surface_response",
    "runtime_tools_guard_response",
    "stackemic_instance",
]
