"""Framework-agnostic artifact loading and response-shaping for Stackemic internal adapter surfaces."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from . import NO_CACHE_HEADERS, InternalSurfaceResponse


@dataclass(frozen=True)
class ArtifactDependencies:
    """Injected runtime callbacks for artifact loading.

    No runtime imports occur in this module; every runtime-coupled operation
    is passed as a callable by the adapter.
    """

    ensure_runtime_registration: Callable[[Any], bool]
    stackemic_instance: Callable[[Any], Any]
    get_project_cache_dir_by_key: Callable[[str], Any]
    build_runtime_instance_id: Callable[[str, int], str]
    touch_runtime_instance: Callable[..., Any]
    getpid: Callable[[], int] = lambda: 0
    is_runtime_cache_disabled: Callable[[], bool] = lambda: False
    force_refresh_handler: Callable[[Any], Any] | None = None
    emit_internal_failure: Callable[[Any, Any, Any | None], None] | None = None
    load_devtools_view_handler: Callable[[str], tuple[Any, Any]] | None = None


def compute_etag(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def compute_devtools_etag(payload: dict[str, Any]) -> str:
    """Hash the complete view content, excluding its refresh timestamp."""
    return compute_etag({key: value for key, value in payload.items() if key != "generated_at"})


def _maybe_inject_etag(payload: dict[str, Any]) -> tuple[dict[str, Any], str]:
    etag = str(payload.get("etag") or "")
    if not etag:
        etag = compute_etag(payload)
        payload = dict(payload)
        payload["etag"] = etag
    return payload, etag


def artifacts_error_response(
    error_message: str,
    status: int,
    code: str | None = None,
    *,
    request: Any,
    deps: ArtifactDependencies,
) -> InternalSurfaceResponse:
    payload: dict[str, Any] = {"error": error_message}
    if code is not None:
        payload["code"] = code
    if deps.emit_internal_failure:
        deps.emit_internal_failure(request, code or error_message, None)
    return InternalSurfaceResponse(payload, status=status)


def _client_artifact_path(cache_dir: Path, request: Any) -> tuple[Path | None, bool]:
    """Resolve the requested client through the ``clients.json`` index.

    Returns ``(path, False)``, ``(None, False)`` when the index is missing or unreadable, and
    ``(None, True)`` when the index does not define the requested client.
    """
    try:
        index = json.loads((cache_dir / "clients.json").read_text(encoding="utf-8"))
        clients = index["clients"]
        requested = getattr(request, "query_params", {}).get("client") or index["default"]
    except (OSError, ValueError, KeyError, TypeError):
        return None, False
    relative = clients.get(requested) if isinstance(clients, dict) else None
    if not isinstance(relative, str):
        return None, True
    return cache_dir / relative, False


def load_runtime_artifacts(
    request: Any,
    deps: ArtifactDependencies,
) -> tuple[dict[str, Any], str, int]:
    try:
        deps.ensure_runtime_registration(request)
        runtime_instance = deps.stackemic_instance(request)
        runtime_ref = getattr(runtime_instance, "runtime_project_ref", None)

        if runtime_ref is None or not getattr(runtime_ref, "key", None):
            failure = artifacts_error_response(
                "runtime registration unavailable", 503, request=request, deps=deps
            )
            return failure.payload, "", failure.status

        pid = int(deps.getpid())
        instance_id = deps.build_runtime_instance_id(str(runtime_ref.key), pid)
        deps.touch_runtime_instance(
            project_key=str(runtime_ref.key), instance_id=instance_id, pid=pid
        )

        if deps.is_runtime_cache_disabled():
            failure = artifacts_error_response(
                "artifacts_unavailable",
                503,
                code="runtime_artifact_cache_disabled",
                request=request,
                deps=deps,
            )
            return failure.payload, "", failure.status

        raw_fresh = getattr(request, "query_params", {}).get("fresh")
        force_refresh = str(raw_fresh or "").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
        if force_refresh and runtime_instance is not None and deps.force_refresh_handler:
            try:
                result = deps.force_refresh_handler(runtime_instance)
                if isinstance(result, tuple) and len(result) >= 2:
                    return result[0], result[1], result[2] if len(result) > 2 else 200
            except Exception:
                failure = artifacts_error_response(
                    "artifacts_unavailable",
                    503,
                    code="runtime_artifact_refresh_failed",
                    request=request,
                    deps=deps,
                )
                return failure.payload, "", failure.status

        cache_dir = deps.get_project_cache_dir_by_key(str(runtime_ref.key))
        artifact_path, unknown_client = _client_artifact_path(cache_dir, request)
        if unknown_client:
            failure = artifacts_error_response(
                "client not defined", 404, code="client_not_defined", request=request, deps=deps
            )
            return failure.payload, "", failure.status
        if artifact_path is None or not artifact_path.exists():
            failure = artifacts_error_response(
                "artifact cache missing", 404, request=request, deps=deps
            )
            return failure.payload, "", failure.status

        try:
            payload = json.loads(artifact_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError, TypeError, UnicodeDecodeError):
            failure = artifacts_error_response(
                "artifact cache invalid json",
                500,
                code="artifact_cache_invalid_json",
                request=request,
                deps=deps,
            )
            return failure.payload, "", failure.status

        if not isinstance(payload, dict) or payload.get("version") != 3:
            failure = artifacts_error_response(
                "artifact cache invalid shape", 500, request=request, deps=deps
            )
            return failure.payload, "", failure.status

        payload_with_etag, etag = _maybe_inject_etag(payload)
        return payload_with_etag, etag, 200

    except (AttributeError, TypeError, OSError):
        failure = artifacts_error_response(
            "runtime registration invalid",
            503,
            request=request,
            deps=deps,
        )
        return failure.payload, "", failure.status


def build_304_or_json_response(
    payload: dict[str, Any],
    etag: str,
    status: int,
    request: Any,
    json_response_factory: Callable[..., Any],
    *,
    default_headers: dict[str, str] | None = None,
) -> Any:
    headers = dict(default_headers or NO_CACHE_HEADERS)
    if etag:
        headers["ETag"] = etag

    if status != 200:
        return json_response_factory(payload, status_code=status, headers=headers)

    incoming = str(getattr(request, "headers", {}).get("if-none-match", "") or "").strip()
    if incoming and incoming == etag:
        return json_response_factory({}, status_code=304, headers=headers)

    return json_response_factory(payload, status_code=200, headers=headers)


def artifacts_surface_response(
    request: Any,
    deps: ArtifactDependencies,
) -> InternalSurfaceResponse:
    payload, etag, status = load_runtime_artifacts(request, deps)
    if status != 200:
        detail = dict(payload)
        if "code" not in detail:
            scope_state = getattr(request, "scope", {}).get("state")
            if isinstance(scope_state, dict):
                failure_code = scope_state.get("failure_code")
                if isinstance(failure_code, str) and failure_code:
                    detail["code"] = failure_code
        return InternalSurfaceResponse(detail, status=status)
    return _conditional_surface_response(request, payload, etag)


def load_devtools_view_data(
    request: Any,
    deps: ArtifactDependencies,
) -> tuple[dict[str, Any] | None, str | None]:
    try:
        deps.ensure_runtime_registration(request)
        runtime_instance = deps.stackemic_instance(request)
        runtime_ref = getattr(runtime_instance, "runtime_project_ref", None)

        if runtime_ref is None or not getattr(runtime_ref, "key", None):
            return None, "runtime_registration_missing"

        project_key = str(runtime_ref.key)
        pid = int(deps.getpid())
        instance_id = deps.build_runtime_instance_id(project_key, pid)
        deps.touch_runtime_instance(project_key=project_key, instance_id=instance_id, pid=pid)

        raw_fresh = getattr(request, "query_params", {}).get("fresh")
        force_refresh = str(raw_fresh or "").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
        if force_refresh and runtime_instance is not None and deps.force_refresh_handler:
            try:
                deps.force_refresh_handler(runtime_instance)
            except Exception:
                return None, "runtime_artifact_refresh_failed"

    except (AttributeError, TypeError, OSError):
        return None, "runtime_registration_invalid"

    if deps.load_devtools_view_handler is None:
        return None, "devtools_view_unavailable"

    graph, cache_error = deps.load_devtools_view_handler(project_key)
    if graph is None:
        return None, cache_error or "devtools_view_cache_missing"

    return graph, None


def devtools_view_surface_response(
    request: Any,
    deps: ArtifactDependencies,
) -> InternalSurfaceResponse:
    graph, error = load_devtools_view_data(request, deps)
    if graph is not None:
        return _conditional_surface_response(request, graph, compute_devtools_etag(graph))

    failure_code = error or "artifact_cache_missing"
    if deps.emit_internal_failure:
        deps.emit_internal_failure(request, failure_code, None)
    detail = {"error": "artifacts_unavailable"}
    if failure_code == "artifact_cache_invalid_shape":
        detail["message"] = "Regenerate runtime artifacts through startup, sync(), or a fresh read."
    if failure_code not in {
        "artifact_cache_missing",
        "runtime_registration_invalid",
        "runtime_registration_missing",
    }:
        detail["code"] = failure_code
    return InternalSurfaceResponse(detail, status=503)


def _conditional_surface_response(
    request: Any,
    payload: dict[str, Any],
    etag: str,
) -> InternalSurfaceResponse:
    headers = {**NO_CACHE_HEADERS, "ETag": etag}
    incoming = str(getattr(request, "headers", {}).get("if-none-match", "") or "").strip()
    if incoming and incoming == etag:
        return InternalSurfaceResponse({}, status=304, headers=headers)
    return InternalSurfaceResponse(payload, status=200, headers=headers)


__all__ = [
    "ArtifactDependencies",
    "InternalSurfaceResponse",
    "artifacts_error_response",
    "artifacts_surface_response",
    "build_304_or_json_response",
    "compute_etag",
    "compute_devtools_etag",
    "devtools_view_surface_response",
    "load_devtools_view_data",
    "load_runtime_artifacts",
]
