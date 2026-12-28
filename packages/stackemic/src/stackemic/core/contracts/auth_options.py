"""The forms of an auth option: a toggle, permission names, or a mapping."""

from __future__ import annotations

from typing import Any, Dict


def without_callables(value: Dict[str, Any]) -> Dict[str, Any]:
    sanitized: Dict[str, Any] = {}
    for key, item in value.items():
        if callable(item):
            continue
        if isinstance(item, dict):
            sanitized[key] = without_callables(item)
        elif isinstance(item, tuple):
            sanitized[key] = [x for x in item if not callable(x)]
        elif isinstance(item, set):
            sanitized[key] = [x for x in item if not callable(x)]
        else:
            sanitized[key] = item
    return sanitized


def normalize_auth(value: Any) -> Dict[str, Any]:
    """Return the auth policy of a shorthand or a mapping.

    A shorthand that turns auth on sets ``required``, so it closes a route that a lower layer
    made public. A mapping changes only the keys that it has.
    """

    if value is None:
        return {}
    if value is False:
        return {"enabled": False}
    if value is True:
        return {"enabled": True, "required": True}
    if isinstance(value, str):
        return {"enabled": True, "required": True, "permissions": [value]}
    if isinstance(value, (list, tuple, set, frozenset)):
        return {
            "enabled": True,
            "required": True,
            "permissions": [str(item) for item in value],
        }
    if not isinstance(value, dict):
        return {"enabled": True, "required": True, "value": value}

    config = without_callables(dict(value))
    if config.keys() & {"role", "roles", "require_all_roles"}:
        raise ValueError(
            "auth has no roles: a route names the permissions that it needs with permissions=[...]"
        )
    if "permission" in config:
        raise ValueError("auth has no permission= option: use permissions=[...]")

    if "permissions" in config:
        item = config["permissions"]
        if isinstance(item, (list, tuple, set)):
            config["permissions"] = [str(v) for v in item]
        else:
            config["permissions"] = [str(item)]

    if "enabled" not in config:
        config["enabled"] = True
    return config


def authored_auth(auth: Any, permissions: Any = None) -> Dict[str, Any]:
    """Return the auth policy of the ``auth`` and ``permissions`` options of a decorator."""

    config = normalize_auth(auth)
    if not permissions:
        return config
    if config.get("permissions"):
        raise ValueError(
            "name the permissions of an endpoint in auth= or in permissions=, not both"
        )
    return {"enabled": True, **config, "permissions": [str(item) for item in permissions]}
