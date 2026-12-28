from __future__ import annotations

from typing import Any, Mapping


def route_endpoint_id(route: Any) -> str:
    doc = getattr(route, "doc", None)
    if isinstance(doc, Mapping):
        for key in ("endpoint_id", "operation_id"):
            value = str(doc.get(key) or "").strip()
            if value:
                return value

    owner = str(getattr(route, "owner", "") or "").strip()
    method_name = str(getattr(route, "method_name", "") or "").strip()
    if owner and method_name:
        return f"{owner}_{method_name}"

    return str(getattr(route, "id", "") or "").strip()
