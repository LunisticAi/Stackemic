"""Cache key generation helpers."""

from __future__ import annotations

import hashlib
import inspect
import json
from collections.abc import Mapping, Sequence
from typing import Any, Callable, Optional, Tuple
from urllib.parse import quote
from uuid import UUID

from stackemic.core.context.endpoint import get_current_endpoint_context
from stackemic.core.identity.tenancy import current_tenant


def generate_cache_key(
    prefix: str,
    func: Callable[..., Any],
    args: Tuple[Any, ...],
    kwargs: dict[str, Any],
    key_template: Optional[str] = None,
    *,
    ownership: Any | None = None,
) -> str:
    """Generate a deterministic cache key for a function call."""

    key_str: str | None = None
    if key_template:
        try:
            key = key_template.format(
                **{name: quote(str(value), safe="") for name, value in kwargs.items()}
            )
            key_str = key
        except KeyError:
            pass

    func_name = f"{func.__module__}.{func.__qualname__}"
    if key_str is None:
        skip_receiver = _has_explicit_receiver(func, args)
        payload = {
            "args": [
                _tagged(arg) for index, arg in enumerate(args) if not (index == 0 and skip_receiver)
            ],
            "kwargs": [[key, _tagged(kwargs[key])] for key in sorted(kwargs)],
        }
        arguments_hash = hashlib.sha256(
            json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
        ).hexdigest()
        key_str = f"{func_name}:{arguments_hash}"

    runtime_identity = _runtime_identity_parts(ownership)
    if runtime_identity:
        canonical = [[key, _canonical_identity(value)] for key, value in runtime_identity]
        identity_hash = hashlib.sha256(
            json.dumps(canonical, separators=(",", ":")).encode()
        ).hexdigest()[:16]
        key_str = f"{key_str}#identity={identity_hash}"
    if len(key_str) > 200:
        key_hash = hashlib.sha256(key_str.encode()).hexdigest()[:16]
        key_str = f"{func_name}:{key_hash}"
    return f"{prefix}:{key_str}"


def generate_request_cache_key(
    path: str,
    query_params: Mapping[str, Any] | Sequence[tuple[str, Any]] | None = None,
    *,
    prefix: str = "stackemic",
    authenticated: bool = False,
    vary_by: Mapping[str, Any] | Sequence[tuple[str, Any]] | None = None,
) -> str:
    """Generate a deterministic cache key from an HTTP path and query params."""

    vary_parts = _identity_parts(vary_by)
    principal_parts = [value for key, value in vary_parts if key == "principal"]
    if authenticated and (
        not principal_parts or any(not _identity_value_present(value) for value in principal_parts)
    ):
        raise ValueError(
            "Authenticated request caching requires explicit vary_by principal identity."
        )
    tenant = current_tenant()
    supplied_tenants = [value for key, value in vary_parts if key == "tenant"]
    if tenant is not None:
        if any(str(value) != tenant for value in supplied_tenants):
            raise ValueError("Client tenant cache identity override is forbidden")
        if not supplied_tenants:
            vary_parts.append(("tenant", tenant))
    if authenticated and any(not _identity_value_present(value) for _, value in vary_parts):
        raise ValueError("Authenticated request caching requires explicit vary_by identity values.")
    normalized_path = "/" + str(path or "").lstrip("/")
    query_parts = _normalized_parts(query_params)
    serialized_query = "&".join(
        f"{quote(key, safe='')}={quote(value, safe='')}"
        for key, value in sorted(query_parts, key=lambda item: item)
    )
    key = normalized_path if not serialized_query else f"{normalized_path}?{serialized_query}"
    if vary_parts:
        canonical_vary = [[key, _canonical_identity(value)] for key, value in vary_parts]
        serialized_vary = json.dumps(
            sorted(
                canonical_vary,
                key=lambda item: json.dumps(item, ensure_ascii=False, separators=(",", ":")),
            ),
            ensure_ascii=False,
            separators=(",", ":"),
        )
        vary_hash = hashlib.sha256(serialized_vary.encode()).hexdigest()[:16]
        key = f"{key}#vary={vary_hash}"
    if len(key) > 200:
        key = f"{normalized_path}:{hashlib.sha256(key.encode()).hexdigest()[:16]}"
    return f"{prefix}:request:{key}"


def _has_explicit_receiver(func: Callable[..., Any], args: Tuple[Any, ...]) -> bool:
    if not args:
        return False
    try:
        first = next(iter(inspect.signature(func).parameters.values()))
    except (StopIteration, TypeError, ValueError):
        return False
    if first.name == "self":
        return True
    return first.name == "cls" and inspect.isclass(args[0])


def _runtime_identity_parts(explicit_ownership: Any | None = None) -> list[tuple[str, Any]]:
    parts: list[tuple[str, Any]] = []
    context = get_current_endpoint_context()
    ownership = explicit_ownership
    if ownership is None and context is not None:
        ownership = getattr(context, "ownership", None)
    if ownership is not None:
        parts.extend(
            (
                ("project", ownership.project_key),
                ("application", ownership.application_id),
                ("endpoint", ownership.endpoint_id),
            )
        )
        if ownership.workspace_id is not None:
            parts.append(("workspace", ownership.workspace_id))
        if ownership.tenant_id is not None:
            parts.append(("tenant", ownership.tenant_id))
        if ownership.principal_id is not None:
            parts.append(("principal", ownership.principal_id))
        return parts
    tenant = current_tenant()
    if tenant is not None:
        parts.append(("tenant", tenant))
    user = getattr(context, "current_user", None) if context is not None else None
    principal = getattr(user, "id", None) if user is not None else None
    if _identity_value_present(principal):
        parts.append(("principal", principal))
    return parts


def _normalized_parts(
    values: Mapping[str, Any] | Sequence[tuple[str, Any]] | None,
) -> list[tuple[str, str]]:
    parts: list[tuple[str, str]] = []
    if values is None:
        return parts
    items = values.items() if isinstance(values, Mapping) else values
    for key, value in items:
        if isinstance(value, (list, tuple)):
            for item in value:
                parts.append((str(key), _serialized_tagged(item)))
        else:
            parts.append((str(key), _serialized_tagged(value)))
    return parts


def _identity_parts(
    values: Mapping[str, Any] | Sequence[tuple[str, Any]] | None,
) -> list[tuple[str, Any]]:
    if values is None:
        return []
    items = values.items() if isinstance(values, Mapping) else values
    return [(str(key), value) for key, value in items]


def _identity_value_present(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, (str, bytes)):
        return bool(value)
    if isinstance(value, Mapping):
        return bool(value) and all(_identity_value_present(item) for item in value.values())
    if isinstance(value, (list, tuple, set, frozenset)):
        return bool(value) and all(_identity_value_present(item) for item in value)
    return True


def _canonical_identity(value: Any) -> Any:
    if value is None:
        return ["none"]
    if isinstance(value, bool):
        return ["bool", value]
    if isinstance(value, int):
        return ["int", str(value)]
    if isinstance(value, float):
        return ["float", repr(value)]
    if isinstance(value, str):
        return ["str", value]
    if isinstance(value, UUID):
        return ["uuid", str(value)]
    if isinstance(value, bytes):
        return ["bytes", value.hex()]
    if isinstance(value, list):
        return ["list", [_canonical_identity(item) for item in value]]
    if isinstance(value, tuple):
        return ["tuple", [_canonical_identity(item) for item in value]]
    if isinstance(value, Mapping):
        items = [
            [_canonical_identity(key), _canonical_identity(item)] for key, item in value.items()
        ]
        return [
            "mapping",
            sorted(
                items,
                key=lambda item: json.dumps(item, ensure_ascii=False, separators=(",", ":")),
            ),
        ]
    if isinstance(value, (set, frozenset)):
        items = [_canonical_identity(item) for item in value]
        return [
            "set" if isinstance(value, set) else "frozenset",
            sorted(
                items,
                key=lambda item: json.dumps(item, ensure_ascii=False, separators=(",", ":")),
            ),
        ]
    raise TypeError(
        "Cache identity values must use stable primitive or structured values, "
        f"not {type(value).__module__}.{type(value).__qualname__}."
    )


def _serialized_tagged(arg: Any) -> str:
    """Keep plain query strings readable and tag every other query value with its type."""

    if isinstance(arg, str):
        return arg
    return json.dumps(_tagged(arg), separators=(",", ":"), sort_keys=True)


def _tagged(arg: Any) -> Any:
    """Return a JSON-safe form of ``arg`` that keeps its type and its nesting."""

    type_name = type(arg).__qualname__
    if arg is None or isinstance(arg, (str, int, float, bool)):
        return [type_name, arg]
    if isinstance(arg, (list, tuple)):
        return [type_name, [_tagged(item) for item in arg]]
    if isinstance(arg, dict):
        items = [[_tagged(key), _tagged(value)] for key, value in arg.items()]
        return [type_name, sorted(items, key=json.dumps)]
    if isinstance(arg, (set, frozenset)):
        return [type_name, sorted((_tagged(item) for item in arg), key=json.dumps)]
    try:
        return [type_name, repr(arg)]
    except Exception:
        return [type_name, str(id(arg))]


__all__ = ["generate_cache_key", "generate_request_cache_key"]
