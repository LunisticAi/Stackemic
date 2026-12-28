"""Route-to-CLI-command projection mapping."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from stackemic.adapters.sdk import (
    ResolvedEndpointDefinition,
    render_endpoint_help,
    resolve_endpoint_access,
    resolve_endpoint_metadata,
)
from stackemic.core.contracts.applications import shared_class_name_hint

from .names import command_tokens_for_route
from .options import ResolvedCliOptions, resolve_cli_options


@dataclass(frozen=True)
class CliRouteMapping:
    route_spec: Any
    command: tuple[str, ...]
    group: str
    namespace: tuple[str, ...]
    auth: str
    output: str
    policy_overrides: dict[str, Any]
    description: str | None
    tags: tuple[str, ...]
    native_options: dict[str, Any] | None = None
    definition: ResolvedEndpointDefinition | None = None
    cli_options: ResolvedCliOptions | None = None
    short_help: str | None = None
    enabled: bool = True
    run_in: str = "worker"


def map_endpoint_definition(
    resolved: ResolvedEndpointDefinition,
    *,
    access: str = "inherit",
    surface_name: str = "cli",
    run_in: str = "worker",
) -> CliRouteMapping:
    """Map one resolved endpoint definition onto the CLI command contract.

    Names, documentation, tags, and access come from the shared graph-derived
    resolvers reading the flat definition; the CLI compiler only supplies
    transport-specific presentation. ``run_in`` is the application default for
    an endpoint that sets none.
    """

    route = resolved.route
    route_id = str(getattr(route, "id", "") or "")
    definition = resolved.definition
    cli = resolve_cli_options(
        definition,
        surface_name=surface_name,
        selector=route_id,
    )
    metadata = resolve_endpoint_metadata(
        definition,
        route,
        interface="cli",
        surface_name=surface_name,
        selector=route_id,
    )
    access_resolved = resolve_endpoint_access(
        access,
        definition,
        route=route,
        interface="cli",
        surface_name=surface_name,
        selector=route_id,
    )
    if cli.command is not None:
        command = tuple(cli.command.split())
    elif metadata.name is not None:
        command = tuple(metadata.name.split("."))
    else:
        command = command_tokens_for_route(route)
    description = render_endpoint_help(metadata.summary, metadata.description) or None
    return CliRouteMapping(
        route_spec=route,
        command=command,
        group=cli.group if cli.group is not None else "default",
        namespace=(),
        auth=access_resolved.access,
        output=cli.output if cli.output is not None else "json",
        policy_overrides=dict(access_resolved.policy_overrides),
        description=description,
        tags=metadata.tags,
        native_options=dict(cli.native_options),
        definition=resolved,
        cli_options=cli,
        short_help=cli.short_help if cli.short_help is not None else (metadata.summary or None),
        enabled=metadata.enabled,
        run_in=cli.run_in if cli.run_in is not None else run_in,
    )


def map_endpoint_definitions(
    resolved: Sequence[ResolvedEndpointDefinition],
    *,
    access: str = "inherit",
    surface_name: str = "cli",
    run_in: str = "worker",
) -> tuple[CliRouteMapping, ...]:
    """Map resolved definitions in canonical order, rejecting duplicate paths."""

    seen: dict[tuple[str, ...], Any] = {}
    mappings: list[CliRouteMapping] = []
    for entry in resolved:
        mapping = map_endpoint_definition(
            entry, access=access, surface_name=surface_name, run_in=run_in
        )
        route_id = str(getattr(entry.route, "id", "") or "")
        if mapping.command in seen:
            first = seen[mapping.command]
            raise ValueError(
                f"Duplicate CLI command {' '.join(mapping.command)} declared by "
                f"'{getattr(first, 'id', '')}' and '{route_id}'."
                f"{shared_class_name_hint(first, entry.route)}"
            )
        seen[mapping.command] = entry.route
        mappings.append(mapping)
    return tuple(mappings)


__all__ = [
    "CliRouteMapping",
    "map_endpoint_definition",
    "map_endpoint_definitions",
]
