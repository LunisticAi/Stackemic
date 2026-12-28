"""CLI adapter entrypoint."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, ClassVar, cast

from stackemic.adapters.sdk import (
    Adapter,
    AdapterBuildResult,
    AdapterContext,
    AdapterOutputKind,
    FactoryRefreshChange,
    PreparedAdapterRefresh,
)

from .projection import CliRouteMapping, build_cli_projection
from .runtime import build_cli_runtime


class TyperAdapter(Adapter):
    name = "cli"
    interface_name = "cli"
    output_kind: ClassVar[AdapterOutputKind] = "server"

    def build(self, ctx: AdapterContext) -> AdapterBuildResult:
        if (getattr(ctx, "adapter_extensions", None) or {}).get("cli"):
            raise ValueError(
                "CLI adapter extension command contributions are unsupported; declare commands in cli.py."
            )
        owner = getattr(getattr(ctx, "bindings", None), "owner_app", None)
        owner_name = str(
            getattr(owner, "name", "") or getattr(ctx, "app_name", "") or "app"
        ).strip()
        # The bootstrap managed surface stays empty; the bound builder
        # (TyperEntrypointRegistry.application) materializes it from endpoint
        # dictionaries through the shared resolver.
        mappings: tuple[CliRouteMapping, ...] = ()
        projection = build_cli_projection(ctx, owner_name, mappings=mappings)
        return replace(
            build_cli_runtime(ctx, owner_name, mappings),
            projection=projection,
        )

    def prepare_refresh(
        self, ctx: AdapterContext, change: FactoryRefreshChange
    ) -> PreparedAdapterRefresh:
        owner = cast(Any, ctx.bindings.owner_app)
        registry = owner.outputs[ctx.output_name].runtime_exports["typer"]
        refresh: PreparedAdapterRefresh = registry.prepare_refresh(ctx, change)
        return refresh
