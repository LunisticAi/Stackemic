from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Any

from stackemic.transport.endpoint import response_transport

logger = logging.getLogger(__name__)


def resolve_base_url(explicit: str) -> str:
    value = (explicit or "").strip()
    if value:
        return value
    return os.getenv("STACKEMIC_BASE_URL", "").strip()


def model_id(model: Any) -> str:
    return f"{getattr(model, '__module__', 'unknown')}.{getattr(model, '__name__', str(model))}"


def build_router_from_config(
    config_graph: Any, *, preferred_primary: str | None = None
) -> dict[str, Any]:
    owners_in_order: list[str] = []
    owner_methods: dict[str, dict[str, Any]] = {}
    if config_graph is not None and hasattr(config_graph, "iter_routes"):
        for route_spec in config_graph.iter_routes():
            owner = str(getattr(route_spec, "owner", "") or "RuntimeConfig")
            if owner not in owner_methods:
                owners_in_order.append(owner)
                owner_methods[owner] = {}

            method_name = str(getattr(route_spec, "method_name", "") or "method")
            route_doc = getattr(route_spec, "doc", {}) or {}
            options = {
                key: route_doc.get(key)
                for key in (
                    "cache_ttl",
                    "rate_limit",
                    "permissions",
                    "validation",
                    "is_async",
                    "autostart",
                    "autostart_scope",
                )
                if route_doc.get(key) not in (None, [], {})
            }
            owner_methods[owner][method_name] = {
                "http_method": getattr(route_spec, "http_method", "GET"),
                "path": getattr(route_spec, "path", ""),
                "route": route_doc.get("route")
                if route_doc.get("route") is not None
                else method_name,
                "options": options,
                "doc": route_doc if isinstance(route_doc, dict) else {},
                "x-stackemic-route": {
                    "response_transport": response_transport(route_spec),
                },
            }

    primary_owner = owners_in_order[0] if owners_in_order else "RuntimeConfig"
    if preferred_primary and preferred_primary in owner_methods:
        primary_owner = preferred_primary
    companions = [
        {"name": owner, "table": owner.lower(), "methods": owner_methods.get(owner, {})}
        for owner in owners_in_order
        if owner != primary_owner
    ]
    primary_methods = owner_methods.get(primary_owner, {})
    return {
        "generated_at": datetime.now(timezone.utc).replace(tzinfo=None).isoformat() + "Z",
        "primary": {
            "name": primary_owner,
            "table": primary_owner.lower(),
            "methods": primary_methods,
        },
        "companions": companions,
        "surfaces": [],
    }


__all__ = [
    "resolve_base_url",
    "model_id",
    "build_router_from_config",
]
