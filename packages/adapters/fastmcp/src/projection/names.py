"""FastMCP naming helpers."""

from __future__ import annotations

from typing import Any

from stackemic.adapters.sdk.mcp_names import MCPNameWarning, mcp_name


def mcp_name_for_route(route_spec: Any, explicit_name: str | None = None) -> str:
    """The published MCP name of one route: portable snake_case, never a dot."""

    return mcp_name(
        getattr(route_spec, "owner", "route"),
        getattr(route_spec, "method_name", "route"),
        explicit_name,
    )


__all__ = ["MCPNameWarning", "mcp_name_for_route"]
