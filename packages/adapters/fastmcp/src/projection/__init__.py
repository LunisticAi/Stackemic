"""FastMCP route and surface projection."""

from __future__ import annotations

from stackemic.adapters.sdk import (
    AdapterContext,
    AdapterProjection,
)

from .annotations import annotations_for_route
from .mapping import MCPRouteMapping, map_endpoint_definition, map_endpoint_definitions
from .names import mcp_name_for_route
from .options import ResolvedMcpOptions, ResolvedMcpRoleOptions, resolve_mcp_options


def build_fastmcp_projection(
    ctx: AdapterContext,
) -> AdapterProjection:
    """Return empty pre-publication topology; native roles publish later."""

    del ctx
    return AdapterProjection()


__all__ = [
    "MCPRouteMapping",
    "ResolvedMcpOptions",
    "ResolvedMcpRoleOptions",
    "annotations_for_route",
    "build_fastmcp_projection",
    "map_endpoint_definition",
    "map_endpoint_definitions",
    "mcp_name_for_route",
    "resolve_mcp_options",
]
