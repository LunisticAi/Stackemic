"""
Lightweight inspection helpers for Stackemic models.
"""

from __future__ import annotations

from typing import Any, Dict, List


def _methods_from_config_graph(cfg: Any) -> List[Dict[str, Any]]:
    methods: List[Dict[str, Any]] = []
    if not hasattr(cfg, "iter_routes"):
        return methods
    for route_spec in cfg.iter_routes():
        route_doc = getattr(route_spec, "doc", {}) or {}
        if not isinstance(route_doc, dict):
            route_doc = {}
        methods.append(
            {
                "name": getattr(route_spec, "method_name", None),
                "http_method": getattr(route_spec, "http_method", None),
                "route": route_doc.get("route"),
                "path_params": route_doc.get("path_params") or [],
                "query_params": route_doc.get("query_params") or [],
                "stream": bool(route_doc.get("stream")),
            }
        )
    return methods


def inspect_model(model: Any) -> Dict[str, Any]:
    """Return a structured summary of a Stackemic StackemicModel or Stack-derived class."""
    if hasattr(model, "get_config") and callable(getattr(model, "get_config")):
        try:
            cfg = model.get_config()  # type: ignore[attr-defined]
        except Exception:
            cfg = {}
    else:
        cfg = {}
    methods = _methods_from_config_graph(cfg)
    http_methods = cfg.get("http_methods") if isinstance(cfg, dict) else None
    if isinstance(http_methods, dict):
        for name, meta in http_methods.items():
            if not isinstance(meta, dict):
                continue
            methods.append(
                {
                    "name": name,
                    "http_method": meta.get("http_method"),
                    "route": meta.get("route"),
                    "path_params": meta.get("path_params") or [],
                    "query_params": meta.get("query_params") or [],
                    "stream": bool(meta.get("stream")),
                }
            )
    elif hasattr(cfg, "routes"):
        for route in getattr(cfg, "routes", []) or []:
            methods.append(
                {
                    "name": getattr(route, "method_name", ""),
                    "http_method": getattr(route, "http_method", ""),
                    "route": getattr(route, "path", ""),
                    "path_params": list(
                        getattr(getattr(route, "type_info", None), "path_params", []) or []
                    ),
                    "query_params": list(
                        getattr(getattr(route, "type_info", None), "query_params", []) or []
                    ),
                    "stream": bool(getattr(getattr(route, "options", None), "stream", False)),
                }
            )
    return {
        "name": getattr(model, "__name__", "Model"),
        "module": getattr(model, "__module__", ""),
        "methods": methods,
    }


__all__ = ["inspect_model"]
