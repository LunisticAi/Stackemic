"""Failure telemetry and error-event enrichment."""

from __future__ import annotations

import inspect
from collections.abc import Mapping, MutableMapping
from typing import Any

from stackemic.core.contracts.config import RouteSpec

from .context import RequestContext
from .observability import build_error_event, set_request_failure_code


def _set_failure_code(context: RequestContext, failure_code: str | None) -> None:
    context.failure_code = failure_code
    set_request_failure_code(context.request, failure_code)


def _record_failure_telemetry(spec: RouteSpec, context: RequestContext, failure_code: str) -> None:
    request = context.request
    if request is None:
        return
    app = getattr(request, "app", None)
    if app is None:
        return
    app_state = getattr(app, "state", None)
    stackemic_instance = (
        getattr(app_state, "stackemic_instance", None) if app_state is not None else None
    )
    instrumentor = getattr(stackemic_instance, "_telemetry_instrumentor", None)
    if instrumentor is None:
        return
    record = getattr(instrumentor, "record_error_by_failure_code", None)
    if callable(record):
        kwargs: dict[str, Any] = {
            "http_method": str(getattr(spec, "http_method", "UNKNOWN")),
            "endpoint": str(getattr(spec, "method_name", "unknown")),
            "application_id": str(getattr(spec, "application_id", None) or "root"),
        }
        try:
            signature = inspect.signature(record)
        except (TypeError, ValueError):
            signature = None
        accepts_kwargs = signature is not None and any(
            parameter.kind is inspect.Parameter.VAR_KEYWORD
            for parameter in signature.parameters.values()
        )
        ownership = context.ownership
        if ownership is not None and (
            accepts_kwargs or (signature is not None and "project_key" in signature.parameters)
        ):
            kwargs["project_key"] = str(getattr(ownership, "project_key", "") or "")
        identities = _request_activation_identities(context.request)
        if identities and (
            accepts_kwargs
            or (signature is not None and "activation_identity" in signature.parameters)
        ):
            kwargs["activation_identity"] = identities
        record(failure_code, **kwargs)


def _request_activation_identities(request: Any) -> tuple[dict[str, str], ...]:
    state = getattr(request, "state", None)
    if isinstance(state, Mapping):
        raw = state.get("stackemic_activation_identities", ())
    else:
        raw = getattr(state, "stackemic_activation_identities", ())
    return tuple(dict(identity) for identity in tuple(raw or ()) if isinstance(identity, Mapping))


def _context_error_event(
    *,
    spec: RouteSpec,
    context: RequestContext,
    failure_code: str,
    status_code: int,
    phase: str,
    exc: Exception,
) -> dict[str, Any]:
    event = build_error_event(
        request=context.request,
        route_spec=spec,
        failure_code=failure_code,
        status_code=status_code,
        phase=phase,
        exc=exc,
    )
    ownership = context.ownership
    if ownership is not None and "project_key" not in event:
        project_key = str(getattr(ownership, "project_key", "") or "")
        if project_key:
            event["project_key"] = project_key
    _bind_error_event_identity(context.request, event)
    return event


def _bind_error_event_identity(request: Any, event: Mapping[str, Any]) -> None:
    state = getattr(request, "state", None)
    if state is None:
        return
    project_key = str(event.get("project_key") or "")
    identities = tuple(
        dict(identity)
        for identity in tuple(event.get("activation_identities") or ())
        if isinstance(identity, Mapping)
    )
    if isinstance(state, MutableMapping):
        if project_key:
            state["project_key"] = project_key
        if identities:
            state["stackemic_activation_identities"] = identities
        return
    if project_key:
        setattr(state, "project_key", project_key)
    if identities:
        setattr(state, "stackemic_activation_identities", identities)
