"""WebMCP artifact projection owned by the WebMCP package."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, cast

from stackemic.plugins.sdk.client_surfaces import ClientSurfaceContext, endpoint_id_for_route
from stackemic.storage.upload import accepts_upload

_NAME_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")


def _requires_upload(route: Any, endpoint: Mapping[str, Any]) -> bool:
    """Whether a caller must send a file: a tool call has JSON input only."""

    body = endpoint.get("request_schema")
    required = body.get("required") or () if isinstance(body, Mapping) else ()
    types = getattr(getattr(route, "type_info", None), "parameters", None) or {}
    return any(accepts_upload(types.get(name)) for name in required)


def webmcp_eligibility(
    route: Any, endpoint: Mapping[str, Any] | None, definition: Mapping[str, Any]
) -> tuple[bool, str | None]:
    """The single eligibility predicate for authored routes and their documentation."""
    if endpoint is None:
        return False, "endpoint-not-in-artifact"
    if endpoint.get("response_transport") in {"sse", "binary"}:
        return False, "unsupported-response-transport"
    if str(endpoint.get("success_status") or "") == "204":
        return False, "no-content-response"
    if str(route.http_method).upper() not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
        return False, "unsupported-http-method"
    if _requires_upload(route, endpoint):
        return False, "file-upload"
    if definition.get("enabled") is False:
        return False, "disabled"
    return True, None


def project_webmcp_surfaces(
    context: ClientSurfaceContext,
    specs: tuple[object, ...],
) -> dict[str, Any]:
    """Project configured WebMCP specs into the package-owned payload."""
    route_list = tuple(context.routes)
    endpoints = context.endpoints
    surfaces: dict[str, dict[str, Any]] = {}
    names: dict[str, dict[str, str | None]] = {}
    from .adapter import WebMCPSurface

    for spec in specs:
        if not isinstance(spec, WebMCPSurface):
            raise TypeError("WebMCP projection expects WebMCPSurface records.")
        surface = spec.name
        output = surfaces.setdefault(surface, {"tools": []})
        surface_names = names.setdefault(surface, {})
        for route in sorted(
            route_list,
            key=lambda item: (
                str(getattr(item, "id", "")),
                str(getattr(item, "owner", "")),
            ),
        ):
            route_id = str(getattr(route, "id", ""))
            if route_id not in spec.route_ids:
                continue
            definition = spec.overrides[route_id]
            endpoint_id = endpoint_id_for_route(route, endpoints)
            endpoint = endpoints.get(endpoint_id) if endpoint_id is not None else None
            eligible, _reason = webmcp_eligibility(route, endpoint, definition)
            if not eligible:
                continue
            endpoint = cast("Mapping[str, Any]", endpoint)
            owner = str(getattr(route, "owner", ""))
            method = str(getattr(route, "method_name", ""))
            base = f"{owner}.{method}"
            namespace = spec.namespace
            name = str(definition.get("name") or (f"{namespace}.{base}" if namespace else base))
            name = _NAME_SAFE.sub("_", name)[:128]
            existing_endpoint_id = surface_names.get(name)
            if existing_endpoint_id == endpoint_id:
                continue
            if existing_endpoint_id is not None:
                raise ValueError(f"Duplicate WebMCP tool name: {name}")
            surface_names[name] = endpoint_id
            doc = getattr(route, "doc", None)
            doc = doc if isinstance(doc, Mapping) else {}
            summary = definition.get("summary", doc.get("summary") or endpoint.get("summary"))
            description = definition.get(
                "description",
                (
                    doc.get("description")
                    or summary
                    or endpoint.get("description")
                    or f"Invoke {base}."
                ),
            )
            output["tools"].append(
                {
                    "endpoint_id": endpoint_id,
                    "name": name,
                    "title": summary if isinstance(summary, str) and summary else None,
                    "description": str(description),
                }
            )
    return {"version": 1, "surfaces": surfaces}


def select_webmcp_surfaces(
    payload: Mapping[str, Any], endpoint_ids: frozenset[str]
) -> dict[str, Any] | None:
    """Keep the tools of the selected endpoints, and the surfaces that still have a tool."""
    surfaces: dict[str, Any] = {}
    for name, surface in payload["surfaces"].items():
        tools = [dict(tool) for tool in surface["tools"] if tool["endpoint_id"] in endpoint_ids]
        if tools:
            surfaces[name] = {**surface, "tools": tools}
    if not surfaces:
        return None
    return {**payload, "surfaces": surfaces}


__all__ = ["project_webmcp_surfaces", "select_webmcp_surfaces", "webmcp_eligibility"]
