"""CLI route mapping and adapter projection."""

from __future__ import annotations

from typing import Any

from stackemic.adapters.sdk import (
    AdapterProjection,
    AdapterRouteExposure,
    adapter_documentation_id,
)

from .mapping import (
    CliRouteMapping,
    map_endpoint_definition,
    map_endpoint_definitions,
)


def build_cli_projection(
    ctx: Any,
    typer_app_name: str,
    *,
    mappings: tuple[CliRouteMapping, ...] | None = None,
) -> AdapterProjection:
    """Build CLI route exposure data from resolved route mappings."""

    resolved_mappings = () if mappings is None else mappings
    return AdapterProjection(
        routes=tuple(
            AdapterRouteExposure(
                route_id=str(getattr(mapping.route_spec, "id", "") or ""),
                output_name=ctx.output_name,
                adapter_name=ctx.adapter_name,
                surface_name=typer_app_name,
                transport="server",
                visible=bool(getattr(mapping, "enabled", True)),
                kind="command",
                name=" ".join(mapping.command),
                tags=mapping.tags,
                description=mapping.description,
                metadata={
                    "documentation_entity_id": adapter_documentation_id(
                        ctx.output_name,
                        typer_app_name,
                        "cli.command",
                        adapter_documentation_id(*mapping.command),
                    )
                }
                if mapping.enabled
                else {},
            )
            for mapping in resolved_mappings
        ),
    )


__all__ = [
    "CliRouteMapping",
    "build_cli_projection",
    "map_endpoint_definition",
    "map_endpoint_definitions",
]
