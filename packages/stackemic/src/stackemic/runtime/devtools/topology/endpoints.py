"""Join native routes with generated client endpoint metadata."""

from __future__ import annotations

from typing import Any


def compile_endpoint_registry(
    strict_endpoints: dict[str, Any],
    native_routes: dict[str, Any],
    route_endpoint_ids: dict[str, str],
) -> dict[str, Any]:
    if set(native_routes) != set(route_endpoint_ids):
        raise ValueError("Native routes must match the route endpoint map")
    endpoints = dict(strict_endpoints)
    seen_sockets: dict[str, dict[str, Any]] = {}
    for route_id, endpoint_id in route_endpoint_ids.items():
        if (
            type(route_id) is not str
            or not route_id
            or type(endpoint_id) is not str
            or not endpoint_id
        ):
            raise ValueError("Runtime topology routes require non-empty endpoint identities")
        route = native_routes[route_id]
        if not isinstance(route, dict):
            raise ValueError("Native route metadata must be an object")
        if not isinstance(route.get("method"), str) or not route["method"]:
            raise ValueError("Native route metadata requires a method")
        if not isinstance(route.get("path"), str) or not route["path"]:
            raise ValueError("Native route metadata requires a path")
        if route["method"] != "WEBSOCKET":
            if endpoint_id not in strict_endpoints:
                raise ValueError("Native HTTP routes must map to strict artifact endpoints")
            continue
        if (
            endpoint_id in strict_endpoints
            and strict_endpoints[endpoint_id].get("method") != "WEBSOCKET"
        ):
            raise ValueError("WebSocket routes must not map to HTTP client endpoints")
        for field in ("stack_id", "model_id", "method_name"):
            if not isinstance(route.get(field), str) or not route[field]:
                raise ValueError(f"Native WebSocket route requires {field}")
        if endpoint_id not in strict_endpoints:
            raise ValueError("Native WebSocket routes must map to strict artifact endpoints")
        if strict_endpoints[endpoint_id].get("path") != route["path"]:
            raise ValueError("Conflicting native WebSocket endpoint identities")
        endpoint = {**strict_endpoints[endpoint_id], **route, "id": endpoint_id}
        if endpoint_id in seen_sockets and seen_sockets[endpoint_id] != endpoint:
            raise ValueError("Conflicting native WebSocket endpoint identities")
        seen_sockets[endpoint_id] = endpoint
        endpoints[endpoint_id] = endpoint
    return endpoints
