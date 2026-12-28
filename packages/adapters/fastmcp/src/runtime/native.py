"""Native visibility helpers for FastMCP managed components."""

from __future__ import annotations

from typing import Any

UNSET = object()


def metadata_value(metadata: Any, key: str, default: Any = UNSET) -> Any:
    """Read one field from a native metadata object without serializing it."""
    if metadata is UNSET or metadata is None:
        return default
    if isinstance(metadata, dict):
        return metadata.get(key, default)
    return getattr(metadata, key, default)


def apply_enabled(component: Any, enabled: Any) -> Any:
    """Mark component through FastMCP's native visibility metadata contract."""
    if enabled is UNSET:
        return component
    meta = dict(getattr(component, "meta", None) or {})
    fastmcp_meta = meta.get("fastmcp", {})
    if not isinstance(fastmcp_meta, dict):
        raise TypeError("FastMCP component meta['fastmcp'] must be a dict.")
    internal = fastmcp_meta.get("_internal", {})
    if not isinstance(internal, dict):
        raise TypeError("FastMCP component meta['fastmcp']['_internal'] must be a dict.")
    meta["fastmcp"] = {
        **fastmcp_meta,
        "_internal": {**internal, "visibility": enabled},
    }
    return component.model_copy(update={"meta": meta})
