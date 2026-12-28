"""Shared route naming, metadata, visibility, and selector helpers."""

from __future__ import annotations

from typing import Any, Mapping


def record_route_state(transport_request: Any, route_spec: Any) -> None:
    """Record which route serves a transport request in its ASGI scope state.

    Request logs and the installed runtime name a request by these values, so they
    never need its path or payload.
    """

    scope = getattr(transport_request, "scope", None)
    if not isinstance(scope, dict):
        return
    state = scope.setdefault("state", {})
    if not isinstance(state, dict):
        return
    state["route_id"] = route_spec.id
    state["route_owner"] = route_spec.owner
    state["route_method"] = route_spec.method_name


def _route_doc(route: Any) -> Mapping[str, Any]:
    doc = getattr(route, "doc", None)
    return doc if isinstance(doc, Mapping) else {}


def route_name(route: Any) -> str:
    owner = str(getattr(route, "owner", "") or "").strip()
    method = str(getattr(route, "method_name", "") or "").strip()
    return f"{owner}:{method}" if owner and method else str(getattr(route, "id", "") or "")


def route_tags(route: Any, *, interface: str | None = None) -> tuple[str, ...]:
    doc = _route_doc(route)
    values: list[Any] = []
    raw_tags = doc.get("tags")
    if isinstance(raw_tags, (list, tuple)):
        values.extend(raw_tags)
    if interface:
        interface_doc = doc.get(interface)
        if isinstance(interface_doc, Mapping):
            interface_tags = interface_doc.get("tags")
            if isinstance(interface_tags, (list, tuple)):
                values.extend(interface_tags)
    return tuple(dict.fromkeys(str(tag).strip() for tag in values if str(tag).strip()))


def route_description(route: Any, *, interface: str | None = None) -> str | None:
    doc = _route_doc(route)
    if interface:
        interface_doc = doc.get(interface)
        if isinstance(interface_doc, Mapping):
            value = interface_doc.get("description")
            if isinstance(value, str) and value.strip():
                return value.strip()
    keys = ("description", "summary")
    for key in keys:
        value = doc.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def is_http_route(route: Any) -> bool:
    return str(getattr(route, "http_method", "") or "").strip().upper() != "WEBSOCKET"


def is_websocket_route(route: Any) -> bool:
    return str(getattr(route, "http_method", "") or "").strip().upper() == "WEBSOCKET"


__all__ = [
    "is_http_route",
    "is_websocket_route",
    "record_route_state",
    "route_description",
    "route_name",
    "route_tags",
]
