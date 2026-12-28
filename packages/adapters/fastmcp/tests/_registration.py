"""Test helpers that add built managed components to a native FastMCP server."""

from __future__ import annotations

from typing import Any

from stackemic.adapters.fastmcp.runtime.resources import build_resource, build_resource_template
from stackemic.adapters.fastmcp.runtime.servers import add_managed_component, build_prompt
from stackemic.adapters.fastmcp.runtime.tools import build_tool


def register_tool(server: Any, ctx: Any, mapping: Any, **kwargs: Any) -> Any:
    return add_managed_component(server, build_tool(ctx, mapping, **kwargs))


def register_resource(server: Any, ctx: Any, mapping: Any) -> Any:
    return add_managed_component(server, build_resource(ctx, mapping))


def register_resource_template(server: Any, ctx: Any, mapping: Any) -> Any:
    return add_managed_component(server, build_resource_template(ctx, mapping))


def register_prompt(server: Any, ctx: Any, mapping: Any) -> Any:
    return add_managed_component(server, build_prompt(ctx, mapping))
