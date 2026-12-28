"""Policy normalization and route-default resolution."""

from __future__ import annotations

import math
from typing import Any, Dict, Optional, Sequence

from stackemic.core.contracts.auth_options import normalize_auth, without_callables

PolicyMap = Dict[str, Dict[str, Any]]


def _deep_clone(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _deep_clone(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_deep_clone(v) for v in value]
    return value


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    result = {k: _deep_clone(v) for k, v in base.items()}
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = _deep_clone(value)
    return result


def merge_policy_maps(base: PolicyMap, override: PolicyMap) -> PolicyMap:
    merged: PolicyMap = {name: _deep_clone(cfg) for name, cfg in base.items()}
    for name, cfg in override.items():
        existing = merged.get(name)
        if isinstance(existing, dict) and isinstance(cfg, dict):
            merged[name] = _deep_merge(existing, cfg)
        else:
            merged[name] = _deep_clone(cfg)
    return merged


def _normalize_toggle(value: Any, *, default_enabled: bool = True) -> Dict[str, Any]:
    if value is None:
        return {"enabled": default_enabled}
    if isinstance(value, bool):
        return {"enabled": value}
    if isinstance(value, dict):
        config = without_callables(dict(value))
        if "enabled" not in config:
            config["enabled"] = default_enabled
        return config
    return {"enabled": default_enabled, "value": value}


def _normalize_rate_limit(value: Any) -> Dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, bool):
        return {"enabled": value}
    if isinstance(value, str):
        return {"enabled": True, "limit": value}
    if isinstance(value, dict):
        config = without_callables(dict(value))
        if "enabled" not in config:
            config["enabled"] = True
        return config
    return {"enabled": True, "limit": str(value)}


def _normalize_resilience(value: Any) -> Dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, bool):
        return {"enabled": value}
    if not isinstance(value, dict):
        raise ValueError("resilience must be a boolean or mapping")

    config = without_callables(dict(value))
    supported = {"enabled", "timeout_seconds", "max_concurrency"}
    unknown = sorted(set(config) - supported)
    if unknown:
        raise ValueError(f"resilience contains unsupported fields: {', '.join(unknown)}")

    enabled = config.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ValueError("resilience.enabled must be a boolean")
    config["enabled"] = enabled

    if "timeout_seconds" in config:
        timeout = config["timeout_seconds"]
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise ValueError("resilience.timeout_seconds must be a finite number > 0")
        timeout = float(timeout)
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("resilience.timeout_seconds must be a finite number > 0")
        config["timeout_seconds"] = timeout

    if "max_concurrency" in config:
        concurrency = config["max_concurrency"]
        if isinstance(concurrency, bool) or not isinstance(concurrency, int) or concurrency <= 0:
            raise ValueError("resilience.max_concurrency must be an integer > 0")

    return config


def normalize_policies(raw: Optional[Dict[str, Any]]) -> PolicyMap:
    if not raw:
        return {}

    normalized: PolicyMap = {}
    for name, value in raw.items():
        key = str(name)
        if key == "auth":
            cfg = normalize_auth(value)
        elif key == "validation":
            cfg = _normalize_toggle(value, default_enabled=True)
        elif key == "rate_limit":
            cfg = _normalize_rate_limit(value)
        elif key == "resilience":
            cfg = _normalize_resilience(value)
        elif key == "events":
            cfg = _normalize_toggle(value, default_enabled=True)
        else:
            cfg = _normalize_toggle(value, default_enabled=True)
        if cfg:
            normalized[key] = cfg
    return normalized


_MAGIC_POLICIES = ("auth", "validation", "rate_limit", "events", "audit", "resilience")


def _collect_magic_policies(source: Any) -> PolicyMap:
    """Merge the policies of each class of ``source``, from the most general to ``source``.

    Each class adds only the variables that it sets itself. An inherited value is already
    merged, and a second merge would undo the ``__policies__`` of the class.
    """

    merged: PolicyMap = {}
    for cls in reversed(getattr(source, "__mro__", ())):
        own = vars(cls)
        bundle = own.get("__policies__")
        if isinstance(bundle, dict):
            merged = merge_policy_maps(merged, normalize_policies(bundle))
        for name in _MAGIC_POLICIES:
            if f"__{name}__" in own:
                value = getattr(cls, f"__{name}__")
                merged = merge_policy_maps(merged, normalize_policies({name: value}))
    return merged


def resolve_route_policies(
    policy_sources: Sequence[Any],
    route_policies: Optional[Dict[str, Any]],
    *,
    stack_policies: Optional[Dict[str, Any]] = None,
) -> PolicyMap:
    """Merge application and plugin defaults, the magic policies of each source, then the route.

    Later sources override earlier ones, and the route decorator overrides them all.
    """

    resolved = normalize_policies(stack_policies or {})
    for source in policy_sources:
        resolved = merge_policy_maps(resolved, _collect_magic_policies(source))
    return merge_policy_maps(resolved, normalize_policies(route_policies))


def _is_enabled(config: Dict[str, Any], *, default: bool = True) -> bool:
    enabled = config.get("enabled")
    if enabled is None:
        return default
    return bool(enabled)
