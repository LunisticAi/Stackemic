"""Core-owned request observability helpers.

This module is intentionally dependency-free with respect to runtime and
transport packages so core request execution can report failures without an
upward runtime import.
"""

from __future__ import annotations

import logging
from typing import Any

from stackemic.security.redaction import redact_request_text, request_credential_values


def _normalize_failure_code(failure_code: str | None) -> str | None:
    if not isinstance(failure_code, str):
        return None
    normalized = failure_code.strip()
    return normalized or None


def _request_state_dict(request: Any | None) -> dict[str, Any] | None:
    if request is None:
        return None
    scope = getattr(request, "scope", None)
    if not isinstance(scope, dict):
        return None
    scope_state = scope.get("state")
    if not isinstance(scope_state, dict):
        return None
    return scope_state


def set_request_failure_code(request: Any, failure_code: str | None) -> None:
    normalized = _normalize_failure_code(failure_code)

    if request is None:
        return

    state = getattr(request, "state", None)
    if state is not None:
        try:
            setattr(state, "failure_code", normalized)
        except Exception:
            pass

    scope_state = _request_state_dict(request)
    if scope_state is not None:
        scope_state["failure_code"] = normalized


def set_request_debug_errors(request: Any, enabled: bool) -> None:
    if request is None:
        return

    value = bool(enabled)
    state = getattr(request, "state", None)
    if state is not None:
        try:
            setattr(state, "debug_errors", value)
        except Exception:
            pass

    scope_state = _request_state_dict(request)
    if scope_state is not None:
        scope_state["debug_errors"] = value


def _request_debug_errors_enabled(request: Any | None) -> bool:
    if request is None:
        return False

    scope_state = _request_state_dict(request)
    if scope_state is not None:
        return bool(scope_state.get("debug_errors"))

    state = getattr(request, "state", None)
    if state is not None:
        try:
            return bool(getattr(state, "debug_errors", False))
        except Exception:
            pass
    return False


def set_request_exception_details(request: Any, exc: BaseException | None) -> None:
    if request is None or exc is None or not _request_debug_errors_enabled(request):
        return

    exception_type = type(exc).__name__
    exception_message = redact_request_text(request, exc)
    state = getattr(request, "state", None)
    if state is not None:
        try:
            setattr(state, "exception_type", exception_type)
            setattr(state, "exception_message", exception_message)
        except Exception:
            pass

    scope_state = _request_state_dict(request)
    if scope_state is not None:
        scope_state["exception_type"] = exception_type
        scope_state["exception_message"] = exception_message


def get_request_failure_code(request: Any) -> str | None:
    if request is None:
        return None

    state = getattr(request, "state", None)
    if state is not None:
        normalized = _normalize_failure_code(getattr(state, "failure_code", None))
        if normalized is not None:
            return normalized

    scope_state = _request_state_dict(request)
    if scope_state is not None:
        return _normalize_failure_code(scope_state.get("failure_code"))
    return None


def _request_id_from_request(request: Any | None) -> str:
    if request is None:
        return ""
    scope_state = _request_state_dict(request)
    if scope_state is not None:
        candidate = scope_state.get("request_id")
        if isinstance(candidate, str):
            return candidate

    state = getattr(request, "state", None)
    if state is not None:
        candidate = getattr(state, "request_id", "")
        if isinstance(candidate, str):
            return candidate
    return ""


def _project_key_from_request(request: Any | None) -> str:
    """Read trusted runtime identity, never credentials or arbitrary headers."""
    if request is None:
        return ""
    scope_state = _request_state_dict(request)
    if scope_state is not None:
        candidate = scope_state.get("project_key")
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    state = getattr(request, "state", None)
    candidate = getattr(state, "project_key", "") if state is not None else ""
    return candidate.strip() if isinstance(candidate, str) else ""


def _activation_identities_from_request(request: Any | None) -> list[dict[str, str]]:
    if request is None:
        return []
    raw: Any = None
    scope_state = _request_state_dict(request)
    if scope_state is not None:
        raw = scope_state.get("stackemic_activation_identities")
    if raw is None:
        state = getattr(request, "state", None)
        raw = getattr(state, "stackemic_activation_identities", None)
    return [dict(identity) for identity in tuple(raw or ()) if isinstance(identity, dict)]


def _activation_identities_from_error(exc: Exception | None) -> list[dict[str, str]]:
    details = getattr(exc, "details", None)
    if not isinstance(details, dict) or not details.get("service"):
        return []
    return [
        {
            "project_key": str(details.get("project_key") or ""),
            "application_id": str(details.get("application") or "root"),
            "scope": str(details.get("scope") or "application"),
            "scope_value": str(details.get("scope_value") or ""),
            "service": str(details.get("service") or ""),
        }
    ]


def _request_method_and_path(request: Any | None) -> tuple[str, str]:
    if request is None:
        return "", ""

    method = getattr(request, "method", "")
    path = ""
    if isinstance(getattr(request, "url", None), object):
        try:
            path = str(getattr(request.url, "path", ""))
        except Exception:
            path = ""
    if not isinstance(path, str) or not path:
        scope = getattr(request, "scope", None)
        if isinstance(scope, dict):
            path = str(scope.get("path", "") or "")

    return str(method or ""), path


def build_error_event(
    *,
    request: Any | None,
    route_spec: Any | None,
    failure_code: str,
    status_code: int,
    phase: str,
    exc: Exception | None,
) -> dict[str, Any]:
    request_method, request_path = _request_method_and_path(request)
    http_method = str(getattr(route_spec, "http_method", "") or request_method)
    path = str(getattr(route_spec, "path", "") or request_path)
    route_owner = str(getattr(route_spec, "owner", "") or "")
    route_method = str(getattr(route_spec, "method_name", "") or "")

    normalized_failure_code = str(_normalize_failure_code(failure_code) or "unknown_error")
    if int(status_code) >= 500:
        set_request_exception_details(request, exc)

    event = {
        "event": "stackemic.request.error",
        "phase": str(phase),
        "request_id": _request_id_from_request(request),
        "failure_code": normalized_failure_code,
        "http_method": http_method,
        "path": path,
        "route_owner": route_owner,
        "route_method": route_method,
        "endpoint_id": str(getattr(route_spec, "id", "") or ""),
        "application_id": str(getattr(route_spec, "application_id", "") or "root"),
        "status_code": int(status_code),
        "exception_type": type(exc).__name__ if exc is not None else "",
        "exception_message": redact_request_text(request, exc) if exc is not None else "",
        "credentials_redacted": bool(request_credential_values(request)),
    }
    project_key = str(getattr(route_spec, "project_key", "") or "") or _project_key_from_request(
        request
    )
    if project_key:
        event["project_key"] = project_key
    activation_identities = _activation_identities_from_request(request)
    if not activation_identities:
        activation_identities = _activation_identities_from_error(exc)
    if activation_identities:
        event["activation_identities"] = activation_identities
    return event


def _status_level(status_code: int) -> int:
    if status_code >= 500:
        return logging.ERROR
    if status_code >= 400:
        return logging.WARNING
    return logging.INFO


def log_error_event(
    logger: Any,
    event: dict[str, Any],
    *,
    exc: Exception | None = None,
) -> None:
    status_code = int(event.get("status_code") or 500)
    level = _status_level(status_code)
    message = str(event.get("event") or "stackemic.request.error")
    exception_message = event.get("exception_message")
    if isinstance(exception_message, str) and exception_message:
        message = f"{message}: {exception_message}"

    emit_exc = (
        exc
        if (status_code >= 500 and exc is not None and not bool(event.get("credentials_redacted")))
        else None
    )
    if hasattr(logger, "log"):
        logger.log(level, message, extra=dict(event), exc_info=emit_exc)
        return
    if level >= logging.ERROR and hasattr(logger, "error"):
        logger.error(message, **event)
        return
    if level >= logging.WARNING and hasattr(logger, "warning"):
        logger.warning(message, **event)
        return
    if hasattr(logger, "info"):
        logger.info(message, **event)


__all__ = [
    "build_error_event",
    "get_request_failure_code",
    "log_error_event",
    "set_request_debug_errors",
    "set_request_exception_details",
    "set_request_failure_code",
]
