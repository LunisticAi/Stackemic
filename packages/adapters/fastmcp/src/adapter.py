"""FastMCP adapter entrypoint."""

from __future__ import annotations

from typing import Any, cast

from stackemic.adapters.sdk import (
    Adapter,
    AdapterBuildResult,
    AdapterContext,
    FactoryRefreshChange,
    PreparedAdapterRefresh,
)

from .projection import build_fastmcp_projection
from .runtime import build_fastmcp_runtime


class FastMCPAdapter(Adapter):
    name = "fastmcp"
    interface_name = "mcp"
    output_kind = "server"

    def build(self, ctx: AdapterContext) -> AdapterBuildResult:
        projection = build_fastmcp_projection(ctx)
        return build_fastmcp_runtime(ctx, projection)

    def prepare_refresh(
        self, ctx: AdapterContext, change: FactoryRefreshChange
    ) -> PreparedAdapterRefresh:
        owner = cast(Any, ctx.bindings.owner_app)
        registry = owner.outputs[ctx.output_name].runtime_exports["fastmcp"]
        refresh: PreparedAdapterRefresh = registry.prepare_refresh(ctx, change)
        return refresh
