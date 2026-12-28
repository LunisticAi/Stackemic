"""WebMCP-specific artifact validation."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

_NAME_SAFE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")


def validate_webmcp_artifact(
    payload: Mapping[str, Any],
    endpoints: Mapping[str, Mapping[str, Any]],
) -> None:
    """Validate WebMCP payload after generic JSON and version checks."""
    if set(payload) != {"version", "surfaces"} or payload.get("version") != 1:
        raise ValueError("Invalid client_surfaces.webmcp")
    surfaces = payload.get("surfaces")
    if not isinstance(surfaces, Mapping) or not surfaces:
        raise ValueError("Invalid client_surfaces.webmcp surfaces")
    for surface, value in surfaces.items():
        if (
            not isinstance(surface, str)
            or not surface
            or surface.strip() != surface
            or not isinstance(value, Mapping)
            or set(value) != {"tools"}
        ):
            raise ValueError(f"Invalid WebMCP surface: {surface}")
        tools = value["tools"]
        if not isinstance(tools, list):
            raise ValueError(f"Invalid WebMCP tools: {surface}")
        names: set[str] = set()
        for tool in tools:
            if not isinstance(tool, Mapping) or set(tool) != {
                "endpoint_id",
                "name",
                "title",
                "description",
            }:
                raise ValueError(f"Invalid WebMCP tool: {surface}")
            endpoint_id = tool.get("endpoint_id")
            name = tool.get("name")
            title = tool.get("title")
            description = tool.get("description")
            if not isinstance(endpoint_id, str) or endpoint_id not in endpoints:
                raise ValueError(f"WebMCP tool references unknown endpoint: {endpoint_id}")
            endpoint = endpoints[endpoint_id]
            if (
                endpoint.get("response_transport") in {"sse", "binary"}
                or str(endpoint.get("success_status") or "") == "204"
            ):
                raise ValueError(f"WebMCP tool references ineligible endpoint: {endpoint_id}")
            if not isinstance(name, str) or _NAME_SAFE.fullmatch(name) is None:
                raise ValueError(f"Invalid WebMCP tool name: {name}")
            if name in names:
                raise ValueError(f"Duplicate WebMCP tool name: {name}")
            names.add(name)
            if title is not None and not isinstance(title, str):
                raise ValueError(f"Invalid WebMCP tool title: {name}")
            if not isinstance(description, str) or not description:
                raise ValueError(f"Invalid WebMCP tool description: {name}")


__all__ = ["validate_webmcp_artifact"]
