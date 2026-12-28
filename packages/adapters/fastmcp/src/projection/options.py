"""Compile one graph endpoint into simple MCP component choices.

An endpoint is a tool by default. A resource URI or ``prompt=True`` replaces
that tool; ``tool=True`` explicitly retains it alongside other components.
Shared endpoint and argument overrides apply to every selected component.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from string import Formatter
from types import MappingProxyType
from typing import Any

from ..content import normalize_tool_content_overrides

ROLE_ORDER = ("tool", "resource", "resource_template", "prompt")
COMMON_ROLE_FIELDS = frozenset(
    {"name", "summary", "description", "tags", "enabled", "access", "arguments"}
)
_COMPONENT_FIELDS = frozenset({"resource", "prompt", "tool", "mime_type", "tool_content"})
_SAFE_ROLE_NATIVE_OPTIONS = frozenset(
    {
        "annotations",
        "app",
        "auth",
        "icons",
        "meta",
        "output_schema",
        "run_in_thread",
        "serializer",
        "task",
        "timeout",
        "title",
        "version",
    }
)
MCP_EXTENSION_FIELDS = _COMPONENT_FIELDS | _SAFE_ROLE_NATIVE_OPTIONS
_RETIRED_ROLE_GUIDANCE = {
    "role": "use 'resource' with a URI or 'prompt': True; tools are the default",
    "roles": "use 'resource', 'prompt': True, and 'tool': True for active components",
    "uri": "use 'resource' with the URI",
    "uri_template": "use 'resource' with the URI template",
    "adapters": "author common and MCP options directly on the endpoint dictionary",
    "native_options": "author native keywords directly beside the common fields",
    "metadata": "use 'meta' for plain-data native metadata",
    "transform_args": "hide arguments with 'hidden' in 'arguments'",
    "exclude_args": "hide arguments with 'hidden' in 'arguments'",
}
_MAPPING_NATIVE_OPTIONS = frozenset({"annotations", "meta", "app", "task"})
# Native values that are plain JSON containers. FastMCP and Pydantic copy and serialize them,
# which a frozen mapping of the endpoint definition does not support.
_JSON_NATIVE_OPTIONS = _MAPPING_NATIVE_OPTIONS | {"icons", "output_schema"}
_PLACEHOLDER_FORMATTER = Formatter()


@dataclass(frozen=True)
class ResolvedMcpRoleOptions:
    """Internal compiled component; never an authoring object."""

    role: str
    common_fields: Mapping[str, Any]
    uri: str | None
    uri_template: str | None
    mime_type: str | None
    tool_content: Mapping[str, Any]
    native_options: Mapping[str, Any]


@dataclass(frozen=True)
class ResolvedMcpOptions:
    roles: tuple[ResolvedMcpRoleOptions, ...]


def resolve_mcp_options(
    definition: Mapping[str, Any] | None,
    *,
    surface_name: str,
    selector: str | None = None,
) -> ResolvedMcpOptions:
    """Select one or more active MCP components with shared graph overrides."""

    context = str(selector or "<unknown>")
    label = f"MCP surface {surface_name!r} endpoint {context!r}"
    if definition is None:
        definition = {}
    if not isinstance(definition, Mapping):
        raise TypeError(
            f"{label} definition must map to a dictionary of options, "
            f"not {type(definition).__name__}."
        )
    for key in definition:
        if key in _RETIRED_ROLE_GUIDANCE:
            raise TypeError(f"{label} cannot use {key!r}: {_RETIRED_ROLE_GUIDANCE[key]}.")
    unknown = sorted(
        str(key) for key in definition if key not in COMMON_ROLE_FIELDS | MCP_EXTENSION_FIELDS
    )
    if unknown:
        raise TypeError(f"{label} has unknown MCP option(s): {', '.join(unknown)}.")

    resource_options = _component_options(definition, "resource", label)
    resource = resource_options.get("uri") if resource_options is not None else None
    if resource_options is not None and (not isinstance(resource, str) or not resource.strip()):
        raise TypeError(f"{label} resource must be a non-empty URI string.")
    if resource is not None:
        try:
            parsed_fields = [
                (name, spec, conversion)
                for _literal, name, spec, conversion in _PLACEHOLDER_FORMATTER.parse(resource)
                if name is not None
            ]
        except ValueError as exc:
            raise ValueError(f"{label} has malformed resource URI template.") from exc
        if any(
            not name or not name.isidentifier() or spec or conversion is not None
            for name, spec, conversion in parsed_fields
        ):
            raise ValueError(f"{label} resource placeholders must be simple argument names.")
        placeholders = [name for name, _spec, _conversion in parsed_fields]
        resource_role = "resource_template" if placeholders else "resource"
    else:
        resource_role = None

    prompt_options = _component_options(definition, "prompt", label)
    tool_options = _component_options(definition, "tool", label)
    prompt = prompt_options is not None
    tool = tool_options is not None or (resource_role is None and not prompt)
    if "tool" in definition and resource_role is None and not prompt:
        raise ValueError(f"{label} is already a tool by default; omit tool=True.")
    if "mime_type" in definition and resource_role is None:
        raise ValueError(f"{label} mime_type is supported only for resources.")
    if "tool_content" in definition and not tool:
        raise ValueError(f"{label} tool_content requires an active tool.")
    roles: list[ResolvedMcpRoleOptions] = []
    for role in ROLE_ORDER:
        if not (role == "tool" and tool or role == resource_role or role == "prompt" and prompt):
            continue
        specific = (
            tool_options
            if role == "tool"
            else resource_options
            if role == resource_role
            else prompt_options
        ) or {}
        common = {key: specific[key] for key in COMMON_ROLE_FIELDS if key in specific}
        mime_type = specific.get("mime_type", definition.get("mime_type"))
        if "mime_type" in specific and role != resource_role:
            raise ValueError(f"{label} mime_type is supported only for resources.")
        if mime_type is not None and (not isinstance(mime_type, str) or not mime_type.strip()):
            raise TypeError(f"{label} mime_type must be a non-empty string.")
        content = specific.get("tool_content", definition.get("tool_content"))
        if "tool_content" in specific and role != "tool":
            raise ValueError(f"{label} tool_content requires an active tool.")
        uri = resource if role == resource_role else None
        roles.append(
            ResolvedMcpRoleOptions(
                role=role,
                common_fields=MappingProxyType(common),
                uri=uri,
                uri_template=uri if role == "resource_template" else None,
                mime_type=mime_type if role == resource_role else None,
                tool_content=(
                    normalize_tool_content_overrides(content)
                    if role == "tool" and content is not None
                    else MappingProxyType({})
                ),
                native_options=MappingProxyType(
                    {
                        **_resolve_native_options(definition, surface_name, context),
                        **_resolve_native_options(specific, surface_name, context),
                    }
                ),
            )
        )
    return ResolvedMcpOptions(roles=tuple(roles))


def _component_options(
    definition: Mapping[str, Any], component: str, label: str
) -> Mapping[str, Any] | None:
    if component not in definition:
        return None
    value = definition[component]
    if component == "resource" and isinstance(value, str):
        return {"uri": value}
    if value is True and component != "resource":
        return {}
    if not isinstance(value, Mapping):
        raise TypeError(
            f"{label} {component} must be "
            + (
                "a non-empty URI string or dictionary with uri."
                if component == "resource"
                else "True or a dictionary."
            )
        )
    accepted = COMMON_ROLE_FIELDS | _SAFE_ROLE_NATIVE_OPTIONS | {"tool_content", "mime_type"}
    if component == "resource":
        accepted = accepted | {"uri"}
    unknown = sorted(str(key) for key in value if key not in accepted)
    if unknown:
        raise TypeError(f"{label} {component} has unknown option(s): {', '.join(unknown)}.")
    return value


def _copy_json_containers(value: Any) -> Any:
    """Materialize frozen JSON containers without converting native option objects."""
    if isinstance(value, Mapping):
        return {key: _copy_json_containers(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_copy_json_containers(item) for item in value]
    return value


def _resolve_native_options(
    options: Mapping[str, Any], surface_name: str, context: str
) -> Mapping[str, Any]:
    """Snapshot safe native keywords; runtime validates each native signature."""

    native: dict[str, Any] = {}
    for key in _SAFE_ROLE_NATIVE_OPTIONS:
        if key not in options:
            continue
        value = options[key]
        if key in _MAPPING_NATIVE_OPTIONS:
            if value is not None and not isinstance(value, Mapping):
                raise TypeError(
                    f"MCP surface {surface_name!r} endpoint {context!r} native option "
                    f"{key!r} must be authored as a dictionary."
                )
        elif key == "icons":
            if value is not None and (
                not isinstance(value, (list, tuple))
                or not all(isinstance(icon, Mapping) for icon in value)
            ):
                raise TypeError(
                    f"MCP surface {surface_name!r} endpoint {context!r} native option "
                    "'icons' must be a list of dictionaries."
                )
        elif key == "title":
            if value is not None and not isinstance(value, str):
                raise TypeError(
                    f"MCP surface {surface_name!r} endpoint {context!r} native option "
                    f"'title' must be a string, not {type(value).__name__}."
                )
        elif key == "version":
            if value is not None and (isinstance(value, bool) or not isinstance(value, (str, int))):
                raise TypeError(
                    f"MCP surface {surface_name!r} endpoint {context!r} native option "
                    f"'version' must be a string or integer, not {type(value).__name__}."
                )
        native[key] = _copy_json_containers(value) if key in _JSON_NATIVE_OPTIONS else value
    return MappingProxyType(native)


__all__ = [
    "COMMON_ROLE_FIELDS",
    "MCP_EXTENSION_FIELDS",
    "ROLE_ORDER",
    "ResolvedMcpOptions",
    "ResolvedMcpRoleOptions",
    "resolve_mcp_options",
]
