"""FastMCP adapter entrypoint."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from stackemic.adapters.sdk import (
    Adapter,
    AdapterBuildResult,
    AdapterContext,
    AdapterOutput,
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

    def server_names(self, output: AdapterOutput) -> tuple[str, ...]:
        registry = output.runtime_exports["fastmcp"]
        return cast(tuple[str, ...], registry.names())

    def serve_merged(
        self,
        output: AdapterOutput,
        source: AdapterOutput,
        *,
        application: str,
        names: Mapping[str, str],
    ) -> None:
        registry = output.runtime_exports["fastmcp"]
        registry.serve_merged(source.runtime_exports["fastmcp"], application, names)
