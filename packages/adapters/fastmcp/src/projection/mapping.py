"""FastMCP mappings projected from resolved endpoint dictionaries."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from string import Formatter
from types import MappingProxyType
from typing import Any

from stackemic.adapters.sdk import (
    ResolvedEndpointArgument,
    ResolvedEndpointDefinition,
    refuse_required_uploads,
    render_endpoint_help,
    resolve_endpoint_access,
    resolve_endpoint_arguments,
    resolve_endpoint_metadata,
)
from stackemic.core.contracts.applications import shared_class_name_hint

from ..specs import FastMCPServerSpec
from .annotations import annotations_for_route
from .idempotency import reject_reserved_argument
from .names import mcp_name_for_route
from .options import COMMON_ROLE_FIELDS, ResolvedMcpRoleOptions, resolve_mcp_options

_PLACEHOLDER_FORMATTER = Formatter()


@dataclass(frozen=True)
class MCPRouteMapping:
    route_spec: Any
    name: str
    kind: str
    server: str
    namespace: str | None
    auth: str
    policy_overrides: dict[str, Any]
    annotations: dict[str, Any]
    description: str | None
    tags: tuple[str, ...]
    title: str | None = None
    version: str | None = None
    icons: tuple[dict[str, Any], ...] = ()
    meta: dict[str, Any] | None = None
    mime_type: str | None = None
    uri: str | None = None
    vector_metadata: dict[str, Any] | None = None
    tool_content: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    native_options: Mapping[str, Any] = field(default_factory=dict)
    definition: ResolvedEndpointDefinition | None = None
    role_options: ResolvedMcpRoleOptions | None = None
    arguments: tuple[ResolvedEndpointArgument, ...] = ()
    enabled: bool = True


def _metadata_value(metadata: Any, key: str) -> Any:
    if isinstance(metadata, dict):
        return metadata.get(key)
    return getattr(metadata, key, None)


def _normalize_vector_metadata(metadata: Any) -> dict[str, Any]:
    raw_indexes = _metadata_value(metadata, "indexes")
    indexes = raw_indexes if isinstance(raw_indexes, (list, tuple)) else ()
    return {
        "model_name": str(_metadata_value(metadata, "model_name") or ""),
        "table_name": _metadata_value(metadata, "table_name"),
        "field": _metadata_value(metadata, "field"),
        "dimension": _metadata_value(metadata, "dimension"),
        "provider": _metadata_value(metadata, "provider"),
        "source_model": _metadata_value(metadata, "source_model"),
        "indexes": tuple(str(index) for index in indexes if str(index)),
        "readiness": str(_metadata_value(metadata, "readiness") or "unknown"),
    }


def _vector_metadata_for_route(route_spec: Any, ctx: Any) -> dict[str, Any] | None:
    owner = str(getattr(route_spec, "owner", "") or "").strip()
    method_name = str(getattr(route_spec, "method_name", "") or "").strip().lower()
    if method_name not in {"search", "reindex"}:
        return None
    for metadata in getattr(ctx, "vectors", ()) or ():
        normalized = _normalize_vector_metadata(metadata)
        if owner and normalized.get("model_name") == owner:
            return normalized
    return None


def _vector_tags(method_name: str, metadata: dict[str, Any] | None) -> tuple[str, ...]:
    if metadata is None:
        return ()
    tags = ["vector", f"vector-{method_name}"]
    provider = metadata.get("provider")
    if provider:
        tags.append(f"vector-provider:{provider}")
    return tuple(tags)


def _vector_description(route_spec: Any, metadata: dict[str, Any] | None) -> str | None:
    if metadata is None:
        return None
    method_name = str(getattr(route_spec, "method_name", "") or "").strip().lower()
    table_name = metadata.get("table_name") or metadata.get("model_name") or "vector index"
    if method_name == "search":
        return f"Search the {table_name} vector index."
    if method_name == "reindex":
        return f"Rebuild the {table_name} vector index."
    return None


def map_endpoint_definition(
    resolved: ResolvedEndpointDefinition,
    ctx: Any,
    *,
    server: str,
    access: str = "inherit",
    surface_name: str = "mcp",
) -> tuple[MCPRouteMapping, ...]:
    """Expand one resolved endpoint into its MCP role mappings in fixed order.

    Names, documentation, tags, access, and arguments come from the graph and
    shared endpoint overrides. A resource URI or prompt selection replaces the
    default tool; tool=True retains it as an additional active component.
    """

    route = resolved.route
    route_id = str(getattr(route, "id", "") or "")
    definition = resolved.definition
    mcp_options = resolve_mcp_options(
        definition,
        surface_name=surface_name,
        selector=route_id,
    )
    common_fields = {key: value for key, value in definition.items() if key in COMMON_ROLE_FIELDS}
    vector_metadata = _vector_metadata_for_route(route, ctx)
    method_name = str(getattr(route, "method_name", "") or "").strip().lower()
    derived_tags = _vector_tags(method_name, vector_metadata)
    derived_description = _vector_description(route, vector_metadata)

    mappings: list[MCPRouteMapping] = []
    for role in mcp_options.roles:
        merged = _merged_role_fields(common_fields, role.common_fields)
        metadata = resolve_endpoint_metadata(
            merged, route, interface="mcp", surface_name=surface_name, selector=route_id
        )
        access_resolved = resolve_endpoint_access(
            access,
            common_fields,
            role.common_fields,
            route=route,
            interface="mcp",
            surface_name=surface_name,
            selector=route_id,
        )
        arguments = resolve_endpoint_arguments(
            ctx,
            route,
            arguments=merged.get("arguments"),
            interface="mcp",
            surface_name=surface_name,
            selector=route_id,
        )
        if metadata.enabled:
            refuse_required_uploads(arguments, route, interface="mcp", surface_name=surface_name)
        uri = _validate_role_projection(route, role, arguments, surface_name, route_id)
        if role.role == "tool" and getattr(route, "idempotency_enabled", False):
            reject_reserved_argument(arguments, surface_name=surface_name, route_id=route_id)
        native_options = role.native_options
        raw_annotations = native_options.get("annotations")
        raw_icons = native_options.get("icons")
        raw_meta = native_options.get("meta")
        raw_title = native_options.get("title")
        raw_version = native_options.get("version")
        description = (
            render_endpoint_help(metadata.summary, metadata.description)
            or derived_description
            or None
        )
        mappings.append(
            MCPRouteMapping(
                route_spec=route,
                name=mcp_name_for_route(route, metadata.name),
                kind=role.role,
                server=server,
                namespace=None,
                auth=access_resolved.access,
                policy_overrides=dict(access_resolved.policy_overrides),
                annotations=annotations_for_route(
                    route,
                    dict(raw_annotations) if isinstance(raw_annotations, Mapping) else None,
                ),
                description=description,
                tags=tuple(dict.fromkeys((*(metadata.tags), *derived_tags))),
                title=raw_title if isinstance(raw_title, str) else None,
                version=raw_version if isinstance(raw_version, str) else None,
                icons=tuple(dict(icon) for icon in raw_icons if isinstance(icon, Mapping))
                if isinstance(raw_icons, (list, tuple))
                else (),
                meta=dict(raw_meta) if isinstance(raw_meta, Mapping) else None,
                mime_type=role.mime_type,
                uri=uri,
                vector_metadata=vector_metadata,
                tool_content=(role.tool_content if role.role == "tool" else MappingProxyType({})),
                native_options=native_options,
                definition=resolved,
                role_options=role,
                arguments=arguments,
                enabled=metadata.enabled,
            )
        )
    return tuple(mappings)


def map_endpoint_definitions(
    resolved: Sequence[ResolvedEndpointDefinition],
    ctx: Any,
    *,
    server: str,
    access: str = "inherit",
    surface_name: str = "mcp",
) -> tuple[MCPRouteMapping, ...]:
    """Map resolved definitions in canonical order, rejecting identity collisions."""

    mappings: list[MCPRouteMapping] = []
    seen: dict[tuple[str, str], Any] = {}
    for entry in resolved:
        route_id = str(getattr(entry.route, "id", "") or "")
        for mapping in map_endpoint_definition(
            entry, ctx, server=server, access=access, surface_name=surface_name
        ):
            component_role = (
                "resource" if mapping.kind in {"resource", "resource_template"} else mapping.kind
            )
            identity = (
                component_role,
                str(mapping.uri)
                if mapping.kind in {"resource", "resource_template"}
                else mapping.name,
            )
            if identity in seen:
                first = seen[identity]
                raise ValueError(
                    f"Duplicate MCP {mapping.kind} identity '{identity[1]}' in server "
                    f"'{server}' declared by '{getattr(first, 'id', '')}' and '{route_id}'."
                    f"{shared_class_name_hint(first, entry.route)}"
                )
            seen[identity] = entry.route
            mappings.append(mapping)
    return tuple(mappings)


def _merged_role_fields(
    common_fields: Mapping[str, Any], role_fields: Mapping[str, Any]
) -> dict[str, Any]:
    """Apply rare component-specific overrides without mutating graph metadata."""

    fields = dict(common_fields)
    for key, value in role_fields.items():
        if key == "tags":
            inherited = fields.get("tags")
            fields["tags"] = (
                tuple(inherited) + tuple(value)
                if isinstance(inherited, (list, tuple))
                else tuple(value)
            )
        elif key == "arguments":
            fields["arguments"] = _merge_argument_fields(fields.get("arguments"), value)
        else:
            fields[key] = value
    return fields


def _merge_argument_fields(endpoint_arguments: Any, role_arguments: Any) -> dict[str, Any]:
    merged: dict[str, Any] = (
        dict(endpoint_arguments) if isinstance(endpoint_arguments, Mapping) else {}
    )
    for name, override in (role_arguments or {}).items():
        base = merged.get(name)
        combined = dict(base) if isinstance(base, Mapping) else {}
        combined.update(dict(override))
        merged[name] = combined
    return merged


def _validate_role_projection(
    route: Any,
    role: ResolvedMcpRoleOptions,
    arguments: tuple[ResolvedEndpointArgument, ...],
    surface_name: str,
    route_id: str,
) -> str | None:
    """Validate one role's resource requirements against the resolved contract."""

    label = f"MCP surface {surface_name!r} endpoint {route_id!r} role {role.role!r}"
    if role.role in {"resource", "resource_template"}:
        if bool(getattr(getattr(route, "options", None), "stream", False)):
            raise ValueError("MCP resources cannot use streaming endpoints.")
    if role.role == "resource":
        if role.uri is None:
            raise ValueError(f"{label} requires an explicit uri.")
        required = [
            argument.public_name
            for argument in arguments
            if argument.required and not argument.hidden
        ]
        if required:
            raise ValueError(
                f"{label} must not require exposed arguments; include "
                f"{required[0]!r} in the resource URI instead."
            )
        return role.uri
    if role.role == "resource_template":
        if role.uri_template is None:
            raise ValueError(f"{label} requires a resource URI with placeholders.")
        _validate_uri_template(role.uri_template, arguments, label)
        return role.uri_template
    return None


def _validate_uri_template(
    uri_template: str,
    arguments: tuple[ResolvedEndpointArgument, ...],
    label: str,
) -> None:
    placeholders = [
        field_name
        for _literal, field_name, _spec, _conversion in _PLACEHOLDER_FORMATTER.parse(uri_template)
        if field_name
    ]
    public = {argument.public_name for argument in arguments if not argument.hidden}
    for name in placeholders:
        if any(argument.hidden and argument.public_name == name for argument in arguments):
            raise ValueError(
                f"{label} URI placeholder {{{name}}} references hidden argument "
                f"{name!r}; hidden arguments cannot appear in a URI template."
            )
        if name not in public:
            raise ValueError(
                f"{label} URI placeholder {{{name}}} is not an exposed public argument."
            )
    missing = sorted(
        {
            argument.public_name
            for argument in arguments
            if argument.required and not argument.hidden
        }
        - set(placeholders)
    )
    if missing:
        raise ValueError(f"{label} URI must include required exposed argument {missing[0]!r}.")


def map_route(
    route_spec: Any,
    ctx: Any,
    server_spec: FastMCPServerSpec,
) -> MCPRouteMapping:
    """Map one route with an empty endpoint dictionary (single default tool)."""

    resolved = ResolvedEndpointDefinition(route=route_spec, definition={})
    return map_endpoint_definition(
        resolved,
        ctx,
        server=server_spec.server,
        access=str(server_spec.auth or "inherit"),
        surface_name=server_spec.server,
    )[0]


__all__ = [
    "MCPRouteMapping",
    "map_endpoint_definition",
    "map_endpoint_definitions",
    "map_route",
]
