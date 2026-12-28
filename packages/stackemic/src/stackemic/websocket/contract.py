"""Native WebSocket argument contracts shared by execution and code generation."""

from __future__ import annotations

import inspect
import json
from typing import Any

from pydantic import TypeAdapter


def parameter_contracts(route: Any) -> dict[str, tuple[TypeAdapter[Any], bool]]:
    parameters = list(inspect.signature(route.handler).parameters.values())[2:]
    result = {}
    for parameter in parameters:
        if parameter.kind not in (parameter.POSITIONAL_OR_KEYWORD, parameter.KEYWORD_ONLY):
            raise TypeError("WebSocket endpoint inputs must be named parameters")
        annotation = route.type_info.parameters.get(parameter.name, Any)
        result[parameter.name] = (
            TypeAdapter(annotation),
            parameter.default is inspect.Parameter.empty,
        )
    return result


def bind_arguments(route: Any, connection: Any) -> dict[str, Any]:
    path = dict(connection.path_params)
    query = dict(connection.query_params)
    contracts = parameter_contracts(route)
    if set(query) - (set(contracts) - set(path)):
        raise ValueError("Unknown WebSocket query parameters")
    result = {}
    for name, (adapter, required) in contracts.items():
        if name in path:
            result[name] = adapter.validate_python(path[name])
        elif name in query:
            value = query[name]
            schema = adapter.json_schema()
            if uses_json_query(schema):
                value = json.loads(value)
            result[name] = adapter.validate_python(value)
        elif required:
            raise ValueError(f"Missing WebSocket argument: {name}")
    return result


def uses_json_query(schema: dict[str, Any]) -> bool:
    if schema.get("type") in ("object", "array") or "$ref" in schema:
        return True
    return any(uses_json_query(item) for item in schema.get("anyOf", []))
