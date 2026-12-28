from __future__ import annotations

import json
from collections.abc import Mapping, Sequence, Set
from dataclasses import is_dataclass
from types import UnionType
from typing import Annotated, Any, Union, cast, get_args, get_origin, is_typeddict

from pydantic import BaseModel as PydanticModel
from stackemic.adapters.sdk import ApplicationInvocationContext, ExecutionRequest
from stackemic.core.contracts.config import RouteSpec
from stackemic.transport.routes import path_parameter_names

from .errors import CliInvocationError
from .workspace import current_cli_workspace

_STRUCTURED_ORIGINS = {
    list,
    dict,
    tuple,
    set,
    frozenset,
    Mapping,
    Sequence,
    Set,
}


def _json_annotation_mode(annotation: Any) -> str | None:
    """Return required/mixed when a CLI annotation contains structured JSON."""

    origin = get_origin(annotation)
    if origin is Annotated:
        args = get_args(annotation)
        return _json_annotation_mode(args[0]) if args else None

    if origin in (Union, UnionType):
        members = [member for member in get_args(annotation) if member is not type(None)]
        modes = [_json_annotation_mode(member) for member in members]
        structured_count = sum(mode is not None for mode in modes)
        if not structured_count:
            return None
        return "required" if structured_count == len(members) else "mixed"

    if origin in _STRUCTURED_ORIGINS or annotation in (dict, Mapping):
        return "required"
    if is_typeddict(annotation) or is_dataclass(annotation):
        return "required"
    if isinstance(annotation, type) and issubclass(annotation, PydanticModel):
        return "required"
    return None


_SEQUENCE_ORIGINS = {list, tuple, set, frozenset, Sequence, Set}


def _json_example(annotation: Any) -> str:
    """Return a short JSON form for the structured branch of a CLI annotation."""

    origin = get_origin(annotation)
    if origin is Annotated:
        return _json_example(get_args(annotation)[0])
    if origin in (Union, UnionType):
        for member in get_args(annotation):
            if _json_annotation_mode(member) is not None:
                return _json_example(member)
    if origin in _SEQUENCE_ORIGINS:
        return '["value"]'
    return '{"key": "value"}'


def _decode_cli_value(*, field_name: str, value: Any, annotation: Any) -> Any:
    if not isinstance(value, str):
        return value

    mode = _json_annotation_mode(annotation)
    if mode is None:
        return value

    raw = value.strip()
    if mode == "mixed" and not raw.startswith(("{", "[")) and raw != "null":
        return value

    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CliInvocationError(
            f"Invalid JSON for CLI option '{field_name}'. "
            f"Expected a JSON value such as '{_json_example(annotation)}'.",
            status=422,
            code="invalid_cli_json",
            details={
                "field": field_name,
                "line": exc.lineno,
                "column": exc.colno,
                "error": exc.msg,
            },
        ) from exc


def _decode_cli_params(route_spec: Any, params: dict[str, Any]) -> dict[str, Any]:
    type_info = getattr(route_spec, "type_info", None)
    annotations = dict(getattr(type_info, "parameters", {}) or {})
    return {
        name: _decode_cli_value(
            field_name=name,
            value=value,
            annotation=annotations.get(name, Any),
        )
        for name, value in params.items()
    }


def _split_params(path: str, kwargs: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    placeholders = set(path_parameter_names(path))
    path_params: dict[str, Any] = {}
    query_params: dict[str, Any] = {}
    for key, value in kwargs.items():
        if value is None:
            continue
        if key in placeholders:
            path_params[key] = value
        else:
            query_params[key] = value
    return path_params, query_params


def build_request(
    *,
    method_name: str,
    path: str,
    http_method: str,
    body: dict[str, Any] | None = None,
    query: dict[str, Any] | None = None,
    invocation_context: ApplicationInvocationContext | None = None,
) -> ExecutionRequest | None:
    from types import SimpleNamespace

    route_spec = SimpleNamespace(
        id=f"{method_name}:{http_method}:{path}",
        owner=method_name.split("_")[0] if "_" in method_name else method_name,
        method_name=method_name,
        path=path,
        http_method=http_method,
        type_info=SimpleNamespace(parameters={}),
        doc={},
        options=SimpleNamespace(stream=False),
        stack_scope_id=None,
    )

    resolved_body = body or {}
    resolved_query = query or {}

    payload = {**resolved_query, **resolved_body}
    path_params, query_params = _split_params(path, payload)
    context = invocation_context or ApplicationInvocationContext()

    return ExecutionRequest(
        route_spec=cast(RouteSpec, route_spec),
        payload=payload,
        transport_request=context.build_transport_request(),
        path_params=path_params,
        query_params=query_params,
        headers=context.headers,
        request_id=context.request_id,
        state={},
    )


def build_request_from_route(
    route_spec: Any,
    kwargs: dict[str, Any],
    *,
    invocation_context: ApplicationInvocationContext | None = None,
) -> ExecutionRequest:
    path = str(getattr(route_spec, "path", ""))
    path_params, query_params = _split_params(path, kwargs)
    path_params = _decode_cli_params(route_spec, path_params)
    query_params = _decode_cli_params(route_spec, query_params)
    workspace = current_cli_workspace()
    workspace_id = str(workspace)
    context = invocation_context or ApplicationInvocationContext()
    transport_request = context.build_transport_request()
    transport_request.state.workspace_id = workspace_id
    return ExecutionRequest(
        route_spec=route_spec,
        payload={**query_params, **path_params},
        transport_request=transport_request,
        path_params=path_params,
        query_params=query_params,
        headers=context.headers,
        request_id=context.request_id,
        ctx={
            "transport": "cli",
            "workspace_path": workspace_id,
        },
        state={"workspace_id": workspace_id},
    )
