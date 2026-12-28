"""FastMCP annotations helpers."""

from __future__ import annotations

from typing import Any, Mapping


def annotations_for_route(
    route_spec: Any,
    explicit: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    method = str(getattr(route_spec, "http_method", "")).upper()
    annotations: dict[str, Any] = {}

    if method == "GET":
        annotations["readOnlyHint"] = True
    elif method in {"PUT", "PATCH", "DELETE"}:
        annotations["destructiveHint"] = True
        annotations["idempotentHint"] = False
    elif method == "POST":
        annotations["idempotentHint"] = False

    annotations.update(dict(explicit or {}))
    return annotations
