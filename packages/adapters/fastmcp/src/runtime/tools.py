"""FastMCP tool registration scaffold."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from copy import deepcopy
from dataclasses import replace
from typing import Any, cast

from fastmcp.tools import ToolResult
from fastmcp.tools.function_tool import FunctionTool
from mcp.types import CallToolResult, TextContent
from pydantic import Field
from stackemic.adapters.sdk import (
    EndpointBindingError,
    ExecutionRequest,
    ExecutionResult,
    ExecutionStream,
    bind_endpoint_arguments,
    build_endpoint_signature,
    to_json_compatible,
)
from stackemic.core.errors import IdempotencyKeyRequired
from stackemic.errors import ErrorDetail, StackemicError, ValidationError
from stackemic.transport.routes import path_parameter_names

from ..content import (
    MCPToolContentPolicy,
    ToolContentSnapshotStore,
    render_tool_result,
    snapshot_owner,
    snapshot_resources_supported,
)
from ..projection.idempotency import (
    IDEMPOTENCY_ARGUMENT,
    IDEMPOTENCY_HEADER,
    IDEMPOTENCY_KEY_ANNOTATION,
    tool_needs_idempotency_key,
)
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
from .results import adapter_error_payload, tool_error_result
from .session_loop import run_managed_operation
from .signatures import fastmcp_return_annotation, public_argument_annotation
from .streaming import collect_mcp_stream

_EMPTY = inspect.Parameter.empty

_SNAPSHOT_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "const": "stackemic.tool_result_snapshot"},
        "version": {"type": "integer", "const": 1},
        "snapshot_id": {"type": "string"},
        "root": {},
        "resource": {
            "type": "object",
            "properties": {"uri": {"type": "string"}},
            "required": ["uri"],
            "additionalProperties": False,
        },
        "pagination": {"type": "object"},
    },
    "required": ["kind", "version", "snapshot_id", "root", "resource"],
}


class _StackemicFunctionTool(FunctionTool):
    # FastMCP 4 removed the tool-level serializer. The native option is kept
    # so authors still control how non-text return values become text.
    serializer: Callable[[Any], Any] | None = Field(default=None, exclude=True)

    def convert_result(self, raw_value: Any) -> ToolResult:
        if isinstance(raw_value, CallToolResult):
            return ToolResult.from_mcp_result(raw_value)
        result = super().convert_result(raw_value)
        if self.serializer is None or isinstance(raw_value, str | ToolResult):
            return result
        text = TextContent(type="text", text=str(self.serializer(raw_value)))
        return result.model_copy(update={"content": [text]})


def is_managed_tool(tool: Any) -> bool:
    """Return whether a tool, or the tool that a transform renamed, runs an endpoint."""
    while (parent := getattr(tool, "parent_tool", None)) is not None:
        tool = parent
    return isinstance(tool, _StackemicFunctionTool)


def _snapshot_capable_output_schema(output_schema: dict[str, Any]) -> dict[str, Any]:
    inline_schema = deepcopy(output_schema)
    combined: dict[str, Any] = {
        "type": "object",
        "anyOf": [inline_schema, deepcopy(_SNAPSHOT_OUTPUT_SCHEMA)],
        "x-stackemic-snapshot-envelope": True,
    }
    for keyword in ("$schema", "$id", "$defs", "definitions"):
        if keyword in inline_schema:
            combined[keyword] = inline_schema.pop(keyword)
    return combined


def _with_snapshot_output_schema(
    tool: _StackemicFunctionTool,
    policy: MCPToolContentPolicy,
    *,
    snapshot_resources: bool,
) -> _StackemicFunctionTool:
    output_schema = tool.output_schema
    if (
        not snapshot_resources
        or policy.decomposition == "never"
        or not isinstance(output_schema, dict)
    ):
        return tool
    return cast(
        _StackemicFunctionTool,
        tool.model_copy(update={"output_schema": _snapshot_capable_output_schema(output_schema)}),
    )


def _native_tool_options(mapping: Any) -> dict[str, Any]:
    """Return live FastMCP tool options without serializing native values.

    The final resolved name, documentation, and tags fill any option the
    endpoint dictionary did not override. Annotations already include authored
    overrides merged with route-derived hints. FastMCP's
    ``output_schema`` distinguishes omitted/``NotSet`` from an explicit
    ``None``; both values pass through untouched.
    """
    options = dict(getattr(mapping, "native_options", {}) or {})
    defaults = {
        "name": getattr(mapping, "name", None),
        "title": getattr(mapping, "title", None),
        "description": getattr(mapping, "description", None),
        "tags": set(getattr(mapping, "tags", ()) or ()),
        "version": getattr(mapping, "version", None),
        "icons": list(getattr(mapping, "icons", ()) or ()) or None,
        "meta": getattr(mapping, "meta", None),
    }
    for key, value in defaults.items():
        if key not in options and value is not None:
            options[key] = value
    annotations = getattr(mapping, "annotations", None)
    if annotations is not None:
        options["annotations"] = dict(annotations)
    # FastMCP.tool translates app into wire metadata.  Keep same native
    # behavior while constructing custom FunctionTool subclass for managed
    # invocation.
    app_option = options.pop("app", None)
    if app_option is not None and app_option is not False:
        from fastmcp.apps import app_config_to_meta_dict

        meta = dict(options.get("meta") or {})
        meta["ui"] = True if app_option is True else app_config_to_meta_dict(app_option)
        options["meta"] = meta

    supported = set(inspect.signature(FunctionTool.from_function).parameters) - {"fn"}
    supported.add("serializer")
    unknown = sorted(set(options) - supported)
    if unknown:
        raise TypeError(
            f"FastMCP tool option(s) unsupported by managed registration: {', '.join(unknown)}"
        )
    return options


def _result_or_error(
    route_spec: Any,
    result: ExecutionResult | ExecutionStream,
    *,
    policy: MCPToolContentPolicy,
    store: ToolContentSnapshotStore,
    owner: str | None,
    snapshot_resources: bool,
    tool_name: str,
) -> Any:
    if isinstance(result, ExecutionStream):
        return result
    if int(result.status) // 100 != 2:
        return tool_error_result(
            route_spec,
            status=result.status,
            payload=to_json_compatible(result.data),
        )
    rendered = render_tool_result(
        to_json_compatible(result.data),
        policy,
        store,
        owner=owner,
        snapshot_resources=snapshot_resources,
        tool_name=tool_name,
    )
    if result.headers.get("Idempotency-Replayed") == "true":
        rendered.meta = {**(rendered.meta or {}), "stackemic": {"idempotency_replayed": True}}
    return rendered


def _path_and_query_params(
    route_spec: Any, kwargs: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    path = str(getattr(route_spec, "path", ""))
    path_params: dict[str, Any] = {}
    query_params: dict[str, Any] = {}
    placeholders = set(path_parameter_names(path))
    for key, value in kwargs.items():
        if key in placeholders:
            path_params[key] = value
        else:
            query_params[key] = value
    return path_params, query_params


def _binding_input_error(exc: EndpointBindingError) -> ValidationError:
    errors = None
    if exc.argument is not None:
        errors = [
            ErrorDetail("unexpected_argument", "Argument is not accepted", field_name=exc.argument)
        ]
    return ValidationError(str(exc), code="invalid_mcp_arguments", errors=errors)


def _take_idempotency_key(kwargs: dict[str, Any]) -> str:
    """Remove the key argument, so that the endpoint and the fingerprint never see it."""

    value = kwargs.pop(IDEMPOTENCY_ARGUMENT, None)
    if value is not None and not isinstance(value, str):
        message = f"Argument '{IDEMPOTENCY_ARGUMENT}' must be a string."
        raise ValidationError(
            message,
            code="invalid_mcp_arguments",
            errors=[ErrorDetail("string_type", message, field_name=IDEMPOTENCY_ARGUMENT)],
        )
    key = (value or "").strip()
    if not key:
        raise IdempotencyKeyRequired(
            f"Argument '{IDEMPOTENCY_ARGUMENT}' is required. Send a new UUID for a new change, "
            "or the key of the first call for a retry."
        )
    return key


async def _invoke_tool(
    ctx: Any,
    mapping: Any,
    kwargs: dict[str, Any],
    *,
    policy: MCPToolContentPolicy,
    store: ToolContentSnapshotStore,
) -> Any:
    public_names = tuple(
        argument.public_name for argument in getattr(mapping, "arguments", ()) or ()
    )
    explicit_context = pop_fastmcp_request_context(kwargs, route_param_names=public_names)
    request_context = await resolve_active_fastmcp_request(explicit_context)
    headers = extract_mcp_headers(request_context)
    auth_mode = str(getattr(mapping, "auth", "inherit") or "inherit")
    if auth_mode == "required" and not headers:
        message = "FastMCP auth is required but no request headers/context were provided."
        return tool_error_result(
            mapping.route_spec,
            status=403,
            payload=adapter_error_payload(
                mapping.route_spec,
                status=403,
                code="mcp_auth_context_missing",
                message=message,
            ),
        )
    # Rejected arguments go to the executor, which reports them only after the
    # identity policies admit the caller.
    input_error: StackemicError | None = None
    payload: dict[str, Any] = {}
    # Connection headers are the same for every call. A key from them would replay the
    # first result for each later change, so only the tool argument supplies the key.
    headers.pop(IDEMPOTENCY_HEADER, None)
    try:
        if tool_needs_idempotency_key(mapping):
            headers[IDEMPOTENCY_HEADER] = _take_idempotency_key(kwargs)
        payload = bind_endpoint_arguments(
            getattr(mapping, "arguments", ()) or (),
            kwargs,
            interface="mcp",
            surface_name=str(getattr(mapping, "server", "mcp") or "mcp"),
            selector=str(getattr(mapping.route_spec, "id", "") or ""),
            validate_inputs=True,
        )
    except EndpointBindingError as exc:
        input_error = _binding_input_error(exc)
    except StackemicError as exc:
        input_error = exc
    path_params, query_params = _path_and_query_params(mapping.route_spec, payload)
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
    transport_request = build_mcp_transport_request(
        headers=headers,
        url=str(getattr(request_context, "url", None) or f"mcp://{mapping.name}"),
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
        input_error=input_error,
    )

    async def execute() -> Any:
        result = await ctx.executor.execute(request)
        if isinstance(result, ExecutionStream):
            collected = await collect_mcp_stream(result)
            if collected.failure is not None:
                return tool_error_result(
                    mapping.route_spec,
                    status=collected.failure.status,
                    payload=collected.failure.payload,
                )
            return render_tool_result(
                collected.chunks,
                policy,
                store,
                owner=snapshot_owner(request_context),
                snapshot_resources=snapshot_resources_supported(request_context),
                tool_name=mapping.name,
            )
        return _result_or_error(
            mapping.route_spec,
            result,
            policy=policy,
            store=store,
            owner=snapshot_owner(request_context),
            snapshot_resources=snapshot_resources_supported(request_context),
            tool_name=mapping.name,
        )

    return await run_managed_operation(ctx, execute)


def apply_native_signature(fn: Any, mapping: Any) -> Any:
    """Render the native component signature from the resolved argument contract.

    Exposed arguments keep their resolved order, names, and defaults while the
    final public description is published as Pydantic metadata on the native
    annotation; hidden arguments are excluded before projection.
    """

    return_annotation = getattr(getattr(mapping.route_spec, "type_info", None), "return_type", None)
    if return_annotation is not None:
        return_annotation = fastmcp_return_annotation(return_annotation)
    signature = build_endpoint_signature(
        [
            replace(
                argument,
                annotation=public_argument_annotation(argument.annotation, argument.description),
            )
            for argument in getattr(mapping, "arguments", ()) or ()
            if not argument.hidden
        ],
        return_annotation=return_annotation if return_annotation is not None else _EMPTY,
    )
    if tool_needs_idempotency_key(mapping):
        signature = signature.replace(
            parameters=[
                *signature.parameters.values(),
                inspect.Parameter(
                    IDEMPOTENCY_ARGUMENT,
                    inspect.Parameter.KEYWORD_ONLY,
                    annotation=IDEMPOTENCY_KEY_ANNOTATION,
                ),
            ]
        )
    fn.__signature__ = signature
    fn.__annotations__ = {
        name: parameter.annotation
        for name, parameter in signature.parameters.items()
        if parameter.annotation is not _EMPTY
    }
    if signature.return_annotation is not _EMPTY:
        fn.__annotations__["return"] = signature.return_annotation
    return fn


def _build_tool_function(
    ctx: Any,
    mapping: Any,
    *,
    policy: MCPToolContentPolicy,
    store: ToolContentSnapshotStore,
) -> Any:
    async def tool(**kwargs: Any) -> Any:
        return await _invoke_tool(
            ctx,
            mapping,
            kwargs,
            policy=policy,
            store=store,
        )

    return tool


def _schema_function(mapping: Any) -> Any:
    async def tool(**kwargs: Any) -> Any:
        raise NotImplementedError

    return apply_native_signature(tool, mapping)


def build_tool(
    ctx: Any,
    mapping: Any,
    *,
    policy: MCPToolContentPolicy | None = None,
    store: ToolContentSnapshotStore | None = None,
) -> Any:
    base_policy = policy or MCPToolContentPolicy()
    effective_policy = base_policy.with_overrides(getattr(mapping, "tool_content", None))
    snapshot_store = store or ToolContentSnapshotStore(base_policy)
    tool = _build_tool_function(
        ctx,
        mapping,
        policy=effective_policy,
        store=snapshot_store,
    )

    # The typed signature publishes the input and output schemas. The registered
    # function keeps an untyped signature, so FastMCP does not validate the
    # arguments before _invoke_tool binds them and the executor admits the caller.
    native_options = _native_tool_options(mapping)
    serializer = native_options.pop("serializer", None)
    native_tool = _StackemicFunctionTool.from_function(
        _schema_function(mapping), **native_options
    ).model_copy(update={"fn": tool, "serializer": serializer})
    native_tool = _with_snapshot_output_schema(
        native_tool,
        effective_policy,
        snapshot_resources=store is not None,
    )
    return apply_enabled(native_tool, bool(getattr(mapping, "enabled", True)))
