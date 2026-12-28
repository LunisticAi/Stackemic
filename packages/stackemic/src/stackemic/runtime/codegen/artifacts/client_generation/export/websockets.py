"""Project native WebSocket routes into the generated client endpoint registry."""

from __future__ import annotations

from typing import Any

from stackemic.websocket.contract import parameter_contracts, uses_json_query

from .endpoints import build_endpoint_registry, collect_endpoints, collect_path_params


def client_endpoint_registry(openapi: Any, routes: tuple[Any, ...]) -> dict[str, dict[str, Any]]:
    """Combine HTTP and native socket contracts without identity collisions."""
    registry = build_endpoint_registry(collect_endpoints(openapi))
    sockets = websocket_endpoints(routes)
    if set(sockets) & set(registry):
        raise ValueError("WebSocket endpoint identity collides with an HTTP endpoint")
    registry.update(sockets)
    return registry


def websocket_endpoints(routes: tuple[Any, ...]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for route in routes:
        if getattr(route, "http_method", None) != "WEBSOCKET":
            continue
        doc = route.doc or {}
        endpoint_id = (
            doc.get("endpoint_id")
            or doc.get("operation_id")
            or f"{route.owner}_{route.method_name}"
        )
        paths = collect_path_params(route.path)
        contracts = parameter_contracts(route)
        schemas = {name: adapter.json_schema() for name, (adapter, _) in contracts.items()}
        queries = [name for name in contracts if name not in paths]
        for name in queries:
            if uses_json_query(schemas[name]):
                schemas[name]["x-stackemic-query-encoding"] = "json"
        payload = {
            "id": endpoint_id,
            "method": "WEBSOCKET",
            "path": route.path,
            "summary": doc.get("summary"),
            "description": doc.get("description"),
            "tags": doc.get("tags", []),
            "pathParams": paths,
            "queryParams": queries,
            "requiredQueryParams": [name for name in queries if contracts[name][1]],
            "pathParamSchemas": {name: schemas.get(name, {}) for name in paths},
            "queryParamSchemas": {name: schemas[name] for name in queries},
            "hasBody": False,
            "requestRequired": False,
            "requestSchema": None,
            "responseSchema": route.options.websocket_message_schema or {},
            "responseTransport": "websocket",
            "streamItemSchema": None,
            "successStatus": None,
            "options": route.options.to_dict(),
        }
        if endpoint_id in result and result[endpoint_id] != payload:
            raise ValueError(f"Conflicting WebSocket endpoint identity: {endpoint_id}")
        result[endpoint_id] = payload
    return result
