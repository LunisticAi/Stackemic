"""Shared endpoint metadata resolution: names, documentation, tags, enabled.

Metadata layers, in precedence order: normalized graph docs (including the
graph's ``doc[interface]`` presentation override), then the authored endpoint
or role dictionary. An omitted field inherits; an empty string explicitly
clears; ``None`` is an error. No Typer or FastMCP imports live here.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .routes import route_tags

_LOGICAL_NAME = re.compile(r"[a-z0-9][a-z0-9_-]*(?:\.[a-z0-9][a-z0-9_-]*)*")


@dataclass(frozen=True)
class ResolvedEndpointMetadata:
    """Effective presentation metadata for one endpoint or MCP role.

    ``name`` is the validated shared logical-name override, or ``None`` when
    native naming derives from the graph owner and method.
    """

    name: str | None
    summary: str
    description: str
    tags: tuple[str, ...]
    enabled: bool


def resolve_endpoint_metadata(
    definition: Mapping[str, Any],
    route: Any,
    *,
    interface: str,
    surface_name: str,
    selector: str | None = None,
) -> ResolvedEndpointMetadata:
    """Resolve names, docs, tags, and enabled state for one endpoint/role."""

    context = str(selector or getattr(route, "id", "") or "<unknown>")

    name: str | None = None
    if "name" in definition:
        name = _validate_logical_name(definition["name"], interface, surface_name, context)

    graph_summary, graph_description = _graph_doc_fields(route, interface)
    return ResolvedEndpointMetadata(
        name=name,
        summary=_text_field(definition, "summary", graph_summary, interface, surface_name, context),
        description=_text_field(
            definition, "description", graph_description, interface, surface_name, context
        ),
        tags=_resolve_tags(
            definition, route_tags(route, interface=interface), interface, surface_name, context
        ),
        enabled=_resolve_enabled(definition, interface, surface_name, context),
    )


def render_endpoint_help(summary: str, description: str) -> str:
    """Render long help: non-empty summary, then description, blank-line joined.

    Identical paragraphs render once so inherited graph docs are not duplicated.
    """

    parts: list[str] = []
    for value in (summary, description):
        text = value.strip() if isinstance(value, str) else ""
        if text and text not in parts:
            parts.append(text)
    return "\n\n".join(parts)


def _graph_doc_fields(route: Any, interface: str) -> tuple[str, str]:
    doc = getattr(route, "doc", None)
    doc = doc if isinstance(doc, Mapping) else {}
    interface_doc = doc.get(interface)
    interface_doc = interface_doc if isinstance(interface_doc, Mapping) else {}
    summary = _first_text(interface_doc.get("summary"), doc.get("summary"))
    description = _first_text(interface_doc.get("description"), doc.get("description"))
    return summary, description


def _first_text(*values: Any) -> str:
    for value in values:
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _text_field(
    definition: Mapping[str, Any],
    field: str,
    inherited: str,
    interface: str,
    surface_name: str,
    context: str,
) -> str:
    if field not in definition:
        return inherited
    value = definition[field]
    if value is None:
        raise TypeError(
            f"{interface} surface {surface_name!r} endpoint {context!r} field {field!r} "
            "must be a string; None is not accepted."
        )
    resolved = apply_text_value(value, inherited)
    if resolved is None:
        raise TypeError(
            f"{interface} surface {surface_name!r} endpoint {context!r} field {field!r} "
            "must be a string or {'append': <string>}, "
            f"not {type(value).__name__}."
        )
    return resolved


def apply_text_value(value: Any, inherited: str) -> str | None:
    """Apply one text layer to the inherited text.

    A string replaces. A mapping with exactly the key ``append`` whose value
    is a string joins to the inherited text with a blank line. Any other value
    returns ``None`` so the caller can raise with its own context.
    """

    if isinstance(value, str):
        return value
    if isinstance(value, Mapping) and set(value) == {"append"} and isinstance(value["append"], str):
        base = inherited.strip()
        return f"{inherited}\n\n{value['append']}" if base else value["append"]
    return None


def _resolve_tags(
    definition: Mapping[str, Any],
    inherited: tuple[str, ...],
    interface: str,
    surface_name: str,
    context: str,
) -> tuple[str, ...]:
    if "tags" not in definition:
        return inherited
    explicit = definition["tags"]
    if not isinstance(explicit, (list, tuple)):
        raise TypeError(
            f"{interface} surface {surface_name!r} endpoint {context!r} tags must be a "
            f"list or tuple of strings, not {type(explicit).__name__}."
        )
    values = list(inherited)
    for tag in explicit:
        if not isinstance(tag, str):
            raise TypeError(
                f"{interface} surface {surface_name!r} endpoint {context!r} tags must be a "
                f"list or tuple of strings, not {type(tag).__name__} items."
            )
        text = tag.strip()
        if text:
            values.append(text)
    return tuple(dict.fromkeys(values))


def _resolve_enabled(
    definition: Mapping[str, Any], interface: str, surface_name: str, context: str
) -> bool:
    enabled = definition.get("enabled", True)
    if not isinstance(enabled, bool):
        raise TypeError(
            f"{interface} surface {surface_name!r} endpoint {context!r} enabled must be a "
            f"boolean, not {type(enabled).__name__}."
        )
    return enabled


def _validate_logical_name(value: Any, interface: str, surface_name: str, context: str) -> str:
    if not isinstance(value, str):
        raise TypeError(
            f"{interface} surface {surface_name!r} endpoint {context!r} name must be a "
            f"string, not {type(value).__name__}."
        )
    if _LOGICAL_NAME.fullmatch(value) is None:
        raise ValueError(
            f"{interface} surface {surface_name!r} endpoint {context!r} name must be a "
            "non-empty lowercase dot-separated logical name using letters, digits, "
            "underscores, or hyphens."
        )
    return value
