"""Graph-derived managed endpoint membership resolution.

`resolve_endpoint_definitions` is the single membership algorithm shared by
the adapter builders. Endpoint, Stack, and Factory selectors are exact
strings resolved against the assembled `ConfigGraph` and the declared Factory
routes carried by the adapter context; author classes are never imported or
executed, and the canonical `ctx.routes` order is preserved regardless of
authored order or container shape.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from ...core.contracts.config import RouteSpec
from .endpoint_arguments import _snapshot_constant
from .selectors import _resolve_expansion

_COMMON_DEFINITION_FIELDS = frozenset(
    {
        "name",
        "summary",
        "description",
        "tags",
        "enabled",
        "access",
        "arguments",
    }
)


@dataclass(frozen=True)
class ResolvedEndpointDefinition:
    """One managed endpoint selected for a surface with its authored overrides.

    ``route`` is the original graph ``RouteSpec`` reference. ``definition`` is
    an immutable snapshot of the authored endpoint dictionary; it is empty for
    fully inherited selections (default-all or wildcard membership).
    """

    route: RouteSpec
    definition: Mapping[str, Any]


def resolve_endpoint_definitions(
    ctx: Any,
    endpoints: Any = None,
    *,
    common: Mapping[str, Mapping[str, Any]] | None = None,
    extend: Mapping[str, Mapping[str, Any]] | None = None,
    access: str = "inherit",
    interface: str,
    surface_name: str,
    extension_fields: Iterable[str] = (),
    include_http_only_routes: bool = False,
) -> tuple[ResolvedEndpointDefinition, ...]:
    """Resolve managed endpoint membership for one builder surface.

    Omitted ``endpoints`` selects all ``ctx.routes``. Explicit selectors
    select a union of exact routes and all-route, Stack, or Factory expansions;
    exact endpoint dictionaries override expanded defaults. A Factory
    expansion selects the routes of the Factory's current revision, so a
    surface resolved again after a Factory refresh follows it.

    ``endpoints`` accepts a bare selector string, a list/tuple of selector
    strings and single-entry selector dictionaries, or a selector-to-options
    mapping; every form normalizes to the same entries and resolves in
    canonical graph order. ``extension_fields`` names the adapter-specific
    option fields accepted beside the common fields; it defaults to no
    extensions. ``include_http_only_routes`` keeps WebSocket and file routes;
    only generated HTTP clients set it.
    """

    routes = tuple(getattr(ctx, "routes", ()) or ())
    accepted_fields = _COMMON_DEFINITION_FIELDS | frozenset(extension_fields)
    entries = (
        _endpoint_entries(endpoints, interface, surface_name, accepted_fields)
        if endpoints is not None
        else ()
    )
    selected: dict[str, tuple[RouteSpec, dict[str, Any]]] = {}
    explicit: dict[str, tuple[RouteSpec, dict[str, Any]]] = {}
    expansions: set[str] = set()
    expanded: set[tuple[str, str]] = set()
    for selector, definition in entries:
        if selector == "*" or selector.endswith(".*"):
            if definition:
                raise TypeError(
                    f"{interface} surface {surface_name!r} expansion {selector!r} "
                    "accepts only an empty options dictionary."
                )
            if selector in expansions:
                raise ValueError(
                    f"Repeated {interface} surface {surface_name!r} expansion selector {selector!r}."
                )
            expansions.add(selector)
            if selector == "*":
                members = routes
            else:
                owner_selector = selector[:-2]
                if not owner_selector or "*" in owner_selector:
                    raise ValueError(
                        f"Malformed {interface} endpoint selector {selector!r} in surface {surface_name!r}."
                    )
                expansion = _resolve_expansion(
                    ctx, owner_selector, f"{interface} surface {surface_name!r}"
                )
                if (expansion.kind, expansion.identity) in expanded:
                    raise ValueError(
                        f"Repeated {interface} surface {surface_name!r} {expansion.kind} "
                        f"selector {expansion.identity!r}."
                    )
                expanded.add((expansion.kind, expansion.identity))
                members = expansion.members
            for route in members:
                selected[str(getattr(route, "id", ""))] = (route, {})
            continue
        route = _resolve_endpoint_selector(routes, selector, interface, surface_name)
        route_id = str(getattr(route, "id", ""))
        if route_id in explicit:
            raise ValueError(_duplicate_message(selector, route_id, interface, surface_name))
        explicit[route_id] = (route, definition)
    selected.update(explicit)
    if endpoints is None:
        selected = {str(getattr(route, "id", "")): (route, {}) for route in routes}

    if common is not None:
        _apply_layer(
            selected,
            common,
            "common",
            routes,
            interface,
            surface_name,
            accepted_fields,
            native_fields=frozenset(extension_fields),
        )
    if extend is not None:
        _apply_layer(selected, extend, "extend", routes, interface, surface_name, accepted_fields)

    if not include_http_only_routes:
        for route_id, (route, _) in selected.items():
            if str(getattr(route, "http_method", "")).upper() == "WEBSOCKET":
                raise ValueError(
                    f"{interface} surface {surface_name!r} cannot select WebSocket route {route_id!r}."
                )
            if bool(getattr(route, "returns_file", False)):
                raise ValueError(
                    f"{interface} surface {surface_name!r} cannot select file route {route_id!r}; "
                    "DownloadFile responses are served over HTTP only."
                )

    resolved: list[ResolvedEndpointDefinition] = []
    for route in routes:
        entry = selected.get(str(getattr(route, "id", "")))
        if entry is None:
            continue
        resolved.append(ResolvedEndpointDefinition(route=route, definition=_freeze(entry[1])))
    return tuple(resolved)


def _apply_layer(
    selected: dict[str, tuple[RouteSpec, dict[str, Any]]],
    layer: Mapping[str, Mapping[str, Any]],
    layer_name: str,
    routes: tuple[RouteSpec, ...],
    interface: str,
    surface_name: str,
    accepted_fields: frozenset[str],
    *,
    native_fields: frozenset[str] = frozenset(),
) -> None:
    """Merge one ``common`` or ``extend`` layer over the selected definitions.

    ``native_fields`` is non-empty only for ``common``: a key accepted by the
    adapter but outside the common fields fails with a pointer to ``extend``.
    """

    if not isinstance(layer, Mapping):
        raise TypeError(f"{interface} surface {surface_name!r} {layer_name} must be a mapping.")
    layered: set[str] = set()
    for selector, definition in layer.items():
        if not isinstance(selector, str) or selector == "*" or selector.endswith(".*"):
            raise TypeError(
                f"{interface} surface {surface_name!r} {layer_name} requires exact endpoint selectors."
            )
        if not isinstance(definition, Mapping):
            raise TypeError(
                f"{interface} surface {surface_name!r} {layer_name} entry {selector!r} must be a dictionary."
            )
        for key in definition:
            if key in native_fields:
                raise TypeError(
                    f"{interface} surface {surface_name!r} {layer_name} entry {selector!r}: "
                    f"{key!r} is native to the {interface} adapter. Put it in extend."
                )
        _validate_definition_shape(
            selector, dict(definition), interface, surface_name, accepted_fields
        )
        route = _resolve_endpoint_selector(routes, selector, interface, surface_name)
        route_id = str(getattr(route, "id", ""))
        if route_id in layered:
            raise ValueError(
                f"Duplicate {interface} surface {surface_name!r} {layer_name} selector for route {route_id!r}."
            )
        layered.add(route_id)
        if route_id not in selected:
            raise ValueError(
                f"{interface} surface {surface_name!r} {layer_name} selector {selector!r} is not selected."
            )
        selected[route_id] = (route, _merge_definition(selected[route_id][1], definition))


def _merge_definition(previous: Mapping[str, Any], definition: Mapping[str, Any]) -> dict[str, Any]:
    """Merge one layer over the previous one.

    ``tags`` append with stable deduplication, ``summary`` and ``description``
    follow the text rule, ``arguments`` merge per argument and per field, and
    every other field uses the last writer.
    """

    merged = {**previous, **definition}
    if isinstance(previous.get("tags"), (list, tuple)) and isinstance(
        definition.get("tags"), (list, tuple)
    ):
        merged["tags"] = tuple(dict.fromkeys((*previous["tags"], *definition["tags"])))
    for field in ("summary", "description"):
        if field in previous and field in definition:
            merged[field] = _merge_text(previous[field], definition[field])
    if isinstance(previous.get("arguments"), Mapping) and isinstance(
        definition.get("arguments"), Mapping
    ):
        merged["arguments"] = {
            **previous["arguments"],
            **{
                key: _merge_argument(previous["arguments"].get(key, {}), value)
                for key, value in definition["arguments"].items()
            },
        }
    return merged


def _merge_argument(previous: Any, value: Any) -> Any:
    if not isinstance(value, Mapping):
        return value
    merged = {**previous, **value} if isinstance(previous, Mapping) else dict(value)
    if isinstance(previous, Mapping) and "description" in previous and "description" in value:
        merged["description"] = _merge_text(previous["description"], value["description"])
    return merged


def _is_append(value: Any) -> bool:
    return (
        isinstance(value, Mapping) and set(value) == {"append"} and isinstance(value["append"], str)
    )


def _merge_text(previous: Any, value: Any) -> Any:
    """Resolve one text layer: a string replaces, an append joins by a blank line."""

    if not _is_append(value):
        return value
    appended = value["append"]
    if isinstance(previous, str):
        return f"{previous}\n\n{appended}" if previous.strip() else appended
    if _is_append(previous):
        return {"append": f"{previous['append']}\n\n{appended}"}
    return value


def _endpoint_entries(
    endpoints: Any,
    interface: str,
    surface_name: str,
    accepted_fields: frozenset[str],
) -> tuple[tuple[str, dict[str, Any]], ...]:
    """Normalize every accepted selection form into selector-to-options entries."""

    if isinstance(endpoints, str):
        return (_selector_entry(endpoints, {}, interface, surface_name, accepted_fields),)
    if isinstance(endpoints, Mapping):
        return tuple(
            _selector_entry(selector, definition, interface, surface_name, accepted_fields)
            for selector, definition in endpoints.items()
        )
    if isinstance(endpoints, (list, tuple)):
        return tuple(
            _sequence_entry(entry, interface, surface_name, accepted_fields) for entry in endpoints
        )
    raise TypeError(
        f"{interface} surface {surface_name!r} endpoints must be a selector string, a "
        "mapping of selector strings to dictionaries, or a list/tuple of selector strings "
        f"and single-entry selector dictionaries, not {type(endpoints).__name__}."
    )


def _selector_entry(
    selector: Any,
    definition: Any,
    interface: str,
    surface_name: str,
    accepted_fields: frozenset[str],
) -> tuple[str, dict[str, Any]]:
    if not isinstance(selector, str):
        raise TypeError(
            f"{interface} surface {surface_name!r} endpoint selectors must be "
            f"strings, not {type(selector).__name__}."
        )
    if not isinstance(definition, dict):
        raise TypeError(
            f"{interface} surface {surface_name!r} endpoint {selector!r} must map "
            f"to a dictionary of options, not {type(definition).__name__}."
        )
    if "*" in selector and selector != "*" and not selector.endswith(".*"):
        raise ValueError(
            f"Malformed {interface} endpoint selector {selector!r} in surface {surface_name!r}."
        )
    _validate_definition_shape(selector, definition, interface, surface_name, accepted_fields)
    return (selector, definition)


def _sequence_entry(
    entry: Any,
    interface: str,
    surface_name: str,
    accepted_fields: frozenset[str],
) -> tuple[str, dict[str, Any]]:
    if isinstance(entry, str):
        return _selector_entry(entry, {}, interface, surface_name, accepted_fields)
    if isinstance(entry, Mapping):
        if len(entry) != 1:
            raise TypeError(
                f"{interface} surface {surface_name!r} endpoint list dictionary entries "
                f"must contain exactly one selector-to-options entry, not {len(entry)}."
            )
        ((selector, definition),) = entry.items()
        return _selector_entry(selector, definition, interface, surface_name, accepted_fields)
    raise TypeError(
        f"{interface} surface {surface_name!r} endpoint list entries must be selector "
        f"strings or single-entry selector dictionaries, not {type(entry).__name__}."
    )


def _validate_definition_shape(
    selector: str,
    definition: dict[str, Any],
    interface: str,
    surface_name: str,
    accepted_fields: frozenset[str],
) -> None:
    for key in definition:
        if key not in accepted_fields:
            raise TypeError(
                f"{interface} surface {surface_name!r} endpoint {selector!r} has "
                f"unknown option {key!r}."
            )


def _resolve_endpoint_selector(
    routes: tuple[RouteSpec, ...], selector: str, interface: str, surface_name: str
) -> RouteSpec:
    exact = [route for route in routes if str(getattr(route, "id", "")) == selector]
    if exact:
        return exact[0]
    qualified = [
        route
        for route in routes
        if f"{getattr(route, 'owner', '')}.{getattr(route, 'method_name', '')}" == selector
    ]
    if len(qualified) == 1:
        return qualified[0]
    if len(qualified) > 1:
        route_ids = ", ".join(sorted(str(getattr(route, "id", "")) for route in qualified))
        raise ValueError(
            f"Ambiguous {interface} endpoint selector {selector!r} in surface "
            f"{surface_name!r}; matching route ids: {route_ids}. Use an exact route id."
        )
    raise ValueError(
        f"Unknown {interface} endpoint selector {selector!r} in surface {surface_name!r}."
    )


def _duplicate_message(selector: str, route_id: str, interface: str, surface_name: str) -> str:
    return (
        f"Duplicate {interface} endpoint selector {selector!r} in surface "
        f"{surface_name!r}; it resolves to route {route_id!r}, which is already "
        "selected by an earlier selector."
    )


def _freeze(value: Any) -> Any:
    """Freeze configuration structure without changing argument default types."""

    if isinstance(value, dict):
        return MappingProxyType(
            {
                key: _freeze_arguments(item)
                if key == "arguments" and isinstance(item, dict)
                else _freeze(item)
                for key, item in value.items()
            }
        )
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    return value


def _freeze_arguments(value: dict[Any, Any]) -> MappingProxyType:
    return MappingProxyType(
        {key: _freeze_argument_options(str(key), item) for key, item in value.items()}
    )


def _freeze_argument_options(name: str, value: Any) -> Any:
    if not isinstance(value, dict):
        return _freeze(value)
    return MappingProxyType(
        {
            key: _snapshot_constant(item, name) if key == "default" else _freeze(item)
            for key, item in value.items()
        }
    )
