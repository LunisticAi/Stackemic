"""FastMCP resource registration scaffold."""

from __future__ import annotations

import inspect
from typing import Any

from stackemic.adapters.sdk import (
    EndpointBindingError,
    ExecutionRequest,
    ExecutionStream,
    bind_endpoint_arguments,
    to_json_compatible,
)
from stackemic.transport.routes import path_parameter_names

from ..request.context import build_mcp_ctx
from ..request.roots import (
    configured_workspace_roots,
    resolve_mcp_workspace_path,
    trusted_workspace_roots,
)
from ..request.transport import (
    build_mcp_transport_request,
    extract_mcp_headers,
    mcp_request_state,
    pop_fastmcp_request_context,
    resolve_active_fastmcp_request,
)
from .native import apply_enabled
from .results import adapter_error_payload, resource_error
from .session_loop import run_managed_operation
from .streaming import collect_mcp_stream
from .tools import apply_native_signature


def _native_options(mapping: Any, native_callable: Any) -> dict[str, Any]:
    """Build native registration options without dropping live values."""
    raw = dict(getattr(mapping, "native_options", {}) or {})
    defaults = {
        "name": getattr(mapping, "name", None),
        "title": getattr(mapping, "title", None),
        "description": getattr(mapping, "description", None),
        "tags": set(getattr(mapping, "tags", ()) or ()),
        "annotations": getattr(mapping, "annotations", None),
        "version": getattr(mapping, "version", None),
        "icons": list(getattr(mapping, "icons", ()) or ()) or None,
        "meta": getattr(mapping, "meta", None),
    }
    for key, value in defaults.items():
        if key not in raw and value is not None:
            raw[key] = value
    accepted = set(inspect.signature(native_callable).parameters)
    accepted.discard("self")
    unknown = sorted(set(raw) - accepted)
    if unknown:
        raise TypeError(
            "FastMCP resource option(s) unsupported by managed registration: " + ", ".join(unknown)
        )
    return raw


def _split_params(route_spec: Any, kwargs: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    path_params: dict[str, Any] = {}
    query_params: dict[str, Any] = {}
    placeholders = set(path_parameter_names(str(getattr(route_spec, "path", ""))))
    for key, value in kwargs.items():
        if key in placeholders:
            path_params[key] = value
        else:
            query_params[key] = value
    return path_params, query_params


async def _invoke(
    ctx: Any,
    mapping: Any,
    kwargs: dict[str, Any],
) -> Any:
    explicit_context = pop_fastmcp_request_context(
        kwargs, route_param_names=_public_argument_names(mapping)
    )
    request_context = await resolve_active_fastmcp_request(explicit_context)
    headers = extract_mcp_headers(request_context)
    auth_mode = str(getattr(mapping, "auth", "inherit") or "inherit")
    if auth_mode == "required" and not headers:
        message = "FastMCP auth is required but no request headers/context were provided."
        raise resource_error(
            mapping.route_spec,
            status=403,
            payload=adapter_error_payload(
                mapping.route_spec,
                status=403,
                code="mcp_auth_context_missing",
                message=message,
            ),
        ) from None
    try:
        payload = bind_endpoint_arguments(
            getattr(mapping, "arguments", ()) or (),
            kwargs,
            interface="mcp",
            surface_name=str(getattr(mapping, "server", "mcp") or "mcp"),
            selector=str(getattr(mapping.route_spec, "id", "") or ""),
        )
    except EndpointBindingError as exc:
        raise resource_error(
            mapping.route_spec,
            status=422,
            payload=adapter_error_payload(
                mapping.route_spec,
                status=422,
                code="invalid_mcp_arguments",
                message=str(exc),
            ),
        ) from None
    path_params, query_params = _split_params(mapping.route_spec, payload)
    request_workspace_path = await resolve_mcp_workspace_path(
        request_context,
        headers=headers,
        transport=str(getattr(request_context, "transport", "") or ""),
        workspace_roots=configured_workspace_roots(ctx, str(getattr(mapping, "server", "") or "")),
    )
    mcp_payload = build_mcp_ctx(
        mapping,
        request_context,
        current_workspace_path=str(request_workspace_path)
        if request_workspace_path is not None
        else None,
        trusted_roots=trusted_workspace_roots(
            request_context,
            str(getattr(request_context, "transport", "") or ""),
            configured_workspace_roots(ctx, str(getattr(mapping, "server", "") or "")),
        ),
    )
    request_state = mcp_request_state(request_context)
    if request_workspace_path is not None:
        request_state["workspace_id"] = str(request_workspace_path)
    request_url = getattr(request_context, "url", None)
    transport_request = build_mcp_transport_request(
        headers=headers,
        url=str(
            request_url
            if request_url and str(request_url) != "mcp://local"
            else str(getattr(mapping, "uri", None) or f"mcp://{mapping.name}")
        ),
        client=getattr(request_context, "client", None),
        state=getattr(request_context, "state", None),
        verified_identity=getattr(request_context, "verified_identity", None),
    )
    if request_workspace_path is not None:
        setattr(transport_request.state, "workspace_id", str(request_workspace_path))
    request = ExecutionRequest(
        route_spec=mapping.route_spec,
        payload={**query_params, **path_params},
        transport_request=transport_request,
        headers=headers,
        path_params=path_params,
        query_params=query_params,
        request_id=getattr(request_context, "request_id", None),
        state=request_state,
        plugins={"mcp": mcp_payload},
        policy_overrides=dict(getattr(mapping, "policy_overrides", {}) or {}),
    )

    async def execute() -> Any:
        result = await ctx.executor.execute(request)
        if isinstance(result, ExecutionStream):
            collected = await collect_mcp_stream(result)
            if collected.failure is not None:
                raise resource_error(
                    mapping.route_spec,
                    status=collected.failure.status,
                    payload=collected.failure.payload,
                )
            return collected.chunks
        if int(result.status) // 100 != 2:
            raise resource_error(
                mapping.route_spec,
                status=result.status,
                payload=to_json_compatible(result.data),
            )
        return to_json_compatible(result.data)

    return await run_managed_operation(ctx, execute)


def _public_argument_names(mapping: Any) -> tuple[str, ...]:
    return tuple(argument.public_name for argument in getattr(mapping, "arguments", ()) or ())


def _build_resource_function(ctx: Any, mapping: Any) -> Any:
    async def resource(**kwargs: Any) -> Any:
        return await _invoke(ctx, mapping, kwargs)

    return apply_native_signature(resource, mapping)


def build_resource(ctx: Any, mapping: Any) -> Any:
    """Build one plain managed resource as a native FunctionResource."""

    resource = _build_resource_function(ctx, mapping)

    from fastmcp.resources.function_resource import FunctionResource

    kwargs = _native_options(mapping, FunctionResource.from_function)
    mime_type = getattr(mapping, "mime_type", None)
    if mime_type and "mime_type" not in kwargs:
        kwargs["mime_type"] = mime_type
    component = FunctionResource.from_function(resource, mapping.uri, **kwargs)
    return apply_enabled(component, bool(getattr(mapping, "enabled", True)))


def build_resource_template(ctx: Any, mapping: Any) -> Any:
    """Build one managed route as FastMCP's native template type."""

    resource = _build_resource_function(ctx, mapping)

    from fastmcp.resources import ResourceTemplate

    kwargs = _native_options(mapping, ResourceTemplate.from_function)
    mime_type = getattr(mapping, "mime_type", None)
    if mime_type and "mime_type" not in kwargs:
        kwargs["mime_type"] = mime_type
    template = ResourceTemplate.from_function(
        resource,
        mapping.uri,
        **kwargs,
    )
    return apply_enabled(template, bool(getattr(mapping, "enabled", True)))
