"""Execution context helpers for transport-neutral route execution."""

from __future__ import annotations

import inspect
from typing import Any, Callable, Mapping, Optional

from stackemic.core.context.capabilities import build_endpoint_capabilities
from stackemic.core.context.endpoint import EndpointContext
from stackemic.core.context.values import ContextBuildError, Ctx, merge_ctx
from stackemic.core.contracts.cancellation import ExecutionCancellation
from stackemic.core.contracts.config import ConfigGraph, RouteSpec
from stackemic.core.identity.ownership import resolve_endpoint_ownership
from stackemic.runtime.serve.context_services.audit import AuditAPI, AuditContext
from stackemic.runtime.serve.context_services.events import EventContext, EventsAPI

from .request import ExecutionRequest


def build_event_context(
    route_spec: RouteSpec,
    execution_request: ExecutionRequest,
    events_api: EventsAPI,
    *,
    project_key: str = "",
) -> EventContext:
    request_id = _extract_request_id(execution_request)
    activations = _activation_identities(execution_request)
    return EventContext(
        stack=getattr(events_api, "stack_name", "stack"),
        owner=_owner_class(route_spec),
        endpoint=route_spec.method_name,
        path=route_spec.path,
        http_method=route_spec.http_method,
        request_id=request_id,
        application_id=str(route_spec.application_id or "root"),
        project_key=str(project_key or "") or _project_key(execution_request, activations),
        activation_identities=activations,
    )


def _owner_class(route_spec: Any) -> str:
    """The owner in event and audit names: the class name, never an application prefix."""
    return str(getattr(route_spec, "owner_class", None) or route_spec.owner)


def build_audit_context(
    route_spec: RouteSpec,
    execution_request: ExecutionRequest,
    config: ConfigGraph,
    audit_api: AuditAPI,
    default_stack_name: str = "stack",
    *,
    project_key: str = "",
) -> AuditContext:
    stack_name = _extract_stack_name(execution_request, default_stack_name)
    model_spec = config.models.get(route_spec.owner_model_id)
    if model_spec is None:
        model_spec = next(
            (
                candidate
                for candidate in config.models.values()
                if candidate.qualified_name == route_spec.owner_model_id
                and candidate.stack_scope_id == route_spec.stack_scope_id
            ),
            None,
        )
    table_name = _resolve_table_name(model_spec, _owner_class(route_spec))
    request_id = _extract_request_id(execution_request)
    activations = _activation_identities(execution_request)

    return AuditContext(
        stack=stack_name,
        owner=_owner_class(route_spec),
        table_name=table_name,
        endpoint=route_spec.method_name,
        path=route_spec.path,
        http_method=route_spec.http_method,
        request_id=request_id,
        application_id=str(route_spec.application_id or "root"),
        project_key=str(project_key or "") or _project_key(execution_request, activations),
        activation_identities=activations,
    )


def build_endpoint_context(
    *,
    route_spec: RouteSpec,
    execution_request: ExecutionRequest,
    transaction: Any,
    events_api: EventsAPI | None,
    audit_api: AuditAPI | None,
    app: Any | None = None,
    capability_app: Any | None = None,
    cancellation: ExecutionCancellation | None = None,
) -> EndpointContext:
    capabilities = build_endpoint_capabilities(
        execution_request=execution_request,
        app=capability_app if capability_app is not None else app,
    )
    app_ctx = resolve_app_ctx(
        app=app,
        execution_request=execution_request,
        route_spec=route_spec,
    )
    request_ctx = merge_ctx(app_ctx, execution_request.ctx)
    plugin_ctx = merge_ctx(execution_request.plugins)
    return EndpointContext(
        app=app,
        request=execution_request.transport_request,
        route_spec=route_spec,
        _ctx=request_ctx,
        _plugins=plugin_ctx,
        _transaction=transaction,
        _job=execution_request.state.get("job"),
        _lease=execution_request.state.get("lease"),
        _events=events_api,
        _audit=audit_api,
        _capabilities=capabilities,
        _activation_identities=_activation_identities(execution_request),
        _ownership=resolve_endpoint_ownership(
            app=app,
            route_spec=route_spec,
            state=execution_request.state,
            request=execution_request.transport_request,
        ),
        _cancellation=cancellation,
    )


def _activation_identities(
    execution_request: ExecutionRequest,
) -> tuple[dict[str, str], ...]:
    raw = execution_request.state.get("activation_identities")
    if raw is None:
        transport_state = getattr(execution_request.transport_request, "state", None)
        raw = getattr(transport_state, "stackemic_activation_identities", ())
    return tuple(dict(identity) for identity in tuple(raw or ()) if isinstance(identity, Mapping))


def _project_key(
    execution_request: ExecutionRequest,
    activations: tuple[dict[str, str], ...],
) -> str:
    if activations:
        return str(activations[0].get("project_key") or "")
    transport_state = getattr(execution_request.transport_request, "state", None)
    return str(getattr(transport_state, "project_key", "") or "")


def resolve_app_ctx(
    *,
    app: Any,
    execution_request: ExecutionRequest,
    route_spec: RouteSpec,
) -> Any:
    runtime_ctx = _runtime_ctx(app)
    if app is None:
        return runtime_ctx

    app_dict = getattr(app, "__dict__", {})
    if not isinstance(app_dict, dict) or "ctx" not in app_dict:
        return runtime_ctx

    app_ctx = app_dict.get("ctx")
    if app_ctx is None:
        return runtime_ctx

    provider_arguments = {
        "request": execution_request.transport_request,
        "route": route_spec,
        "payload": execution_request.payload,
        "app": app,
        "request_ctx": execution_request.ctx,
    }
    if callable(app_ctx):
        app_ctx = app_ctx(**provider_arguments)
        if not isinstance(app_ctx, Mapping):
            raise ContextBuildError("App-level ctx provider must return a mapping.")
    if not isinstance(app_ctx, Mapping):
        raise ContextBuildError("Stackemic.ctx must be a mapping, callable provider, or None.")
    return _select_application_ctx(
        merge_ctx(_render_merged_contexts(app_ctx, app, provider_arguments), runtime_ctx),
        route_spec=route_spec,
    )


def _render_merged_contexts(
    app_ctx: Mapping[str, Any], app: Any, arguments: Mapping[str, Any]
) -> Mapping[str, Any]:
    """Replace the ``ctx`` provider of each merged application, at any depth, by its values."""

    children = getattr(app, "merged_applications", None)
    applications = app_ctx.get("apps")
    if not isinstance(children, tuple) or not isinstance(applications, Mapping):
        return app_ctx
    rendered = dict(applications)
    for child in children:
        value = applications.get(child.name)
        if callable(value):
            value = value(**arguments)
            if value is None:
                value = {}
        if value is None:
            continue
        if not isinstance(value, Mapping):
            raise ContextBuildError(
                f"The ctx provider of application '{child.name}' must return a mapping."
            )
        rendered[child.name] = _render_merged_contexts(value, child, arguments)
    return {**app_ctx, "apps": rendered}


def _select_application_ctx(app_ctx: Mapping[str, Any], *, route_spec: RouteSpec) -> Ctx:
    application_id = str(getattr(route_spec, "application_id", "") or "")
    if not application_id:
        return merge_ctx(app_ctx)
    applications = app_ctx.get("apps")
    if not isinstance(applications, Mapping):
        raise ContextBuildError(
            f"Merged application '{application_id}' has no app-scoped runtime context."
        )
    child_ctx = applications.get(application_id)
    if not isinstance(child_ctx, Mapping):
        raise ContextBuildError(
            f"Merged application '{application_id}' runtime context must be a mapping."
        )
    return merge_ctx(app_ctx, child_ctx)


def _runtime_ctx(app: Any) -> Ctx:
    return Ctx()


def resolve_vector_backend(app: Any) -> Any:
    """Discover the active vector backend from the app/runtime state.

    Route executors can call this to obtain the configured backend
    without directly accessing internal app state.
    Returns None when no backend is configured or the app is unavailable.
    """
    if app is None:
        return None
    app_dict = getattr(app, "__dict__", None)
    if not isinstance(app_dict, dict) or "vector_backend" not in app_dict:
        return None
    return app_dict.get("vector_backend")


def bind_endpoint_context(
    *,
    method_handler: Callable,
    endpoint_context: EndpointContext,
) -> Callable:
    if inspect.iscoroutinefunction(method_handler):

        async def async_bound(**kwargs: Any) -> Any:
            return await method_handler(endpoint_context, **kwargs)

        return async_bound

    def bound(**kwargs: Any) -> Any:
        return method_handler(endpoint_context, **kwargs)

    return bound


def _extract_stack_name(
    execution_request: ExecutionRequest,
    default_stack_name: str,
) -> str:
    explicit = execution_request.state.get("stack_name")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    app_name = execution_request.state.get("app_name")
    if isinstance(app_name, str) and app_name.strip():
        return app_name.strip()
    return default_stack_name


def _extract_request_id(execution_request: ExecutionRequest) -> Optional[str]:
    if isinstance(execution_request.request_id, str):
        request_id = execution_request.request_id.strip()
        if request_id:
            return request_id

    state_request_id = execution_request.state.get("request_id")
    if isinstance(state_request_id, str):
        stripped = state_request_id.strip()
        if stripped:
            return stripped

    raw_headers = getattr(execution_request.transport_request, "headers", None)
    if isinstance(raw_headers, dict):
        header_request_id = str(raw_headers.get("x-request-id", "")).strip()
        if header_request_id:
            return header_request_id

    return None


def _resolve_table_name(
    model_spec: Any,
    fallback_owner: str,
) -> str:
    if model_spec is not None:
        table_name = getattr(model_spec, "tablename", None)
        if isinstance(table_name, str) and table_name.strip():
            return table_name.strip()
    return fallback_owner.lower()


__all__ = [
    "build_event_context",
    "build_audit_context",
    "build_endpoint_context",
    "bind_endpoint_context",
    "resolve_vector_backend",
]
