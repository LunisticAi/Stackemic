"""Trusted request-scoped tenant identity."""

from __future__ import annotations

import base64
import binascii
import contextlib
import contextvars
from collections.abc import Iterator
from typing import Any

_CURRENT_TENANT: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "stackemic_tenant", default=None
)
_IDENTITY_VERSION = "v1"


def normalize_tenant(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValueError("Trusted tenant identity must be a string or integer")
    normalized = str(value).strip()
    if not normalized or len(normalized) > 256:
        raise ValueError("Trusted tenant identity must contain 1 to 256 characters")
    if normalized in {".", ".."} or any(
        char in "/\\" or ord(char) < 32 or ord(char) == 127 for char in normalized
    ):
        raise ValueError(
            "Trusted tenant identity must not contain path separators or control characters"
        )
    return normalized


def current_tenant() -> str | None:
    return _CURRENT_TENANT.get()


def qualify_tenant_identity(tenant: str, value: Any) -> str:
    tenant_token = base64.urlsafe_b64encode(str(tenant).encode()).decode().rstrip("=")
    value_token = base64.urlsafe_b64encode(str(value).encode()).decode().rstrip("=")
    return f"{_IDENTITY_VERSION}.{tenant_token}.{value_token}"


def unqualify_tenant_identity(tenant: str, value: Any) -> str:
    normalized = str(value)
    tenant_token = base64.urlsafe_b64encode(str(tenant).encode()).decode().rstrip("=")
    prefix = f"{_IDENTITY_VERSION}.{tenant_token}."
    if not normalized.startswith(prefix):
        return normalized
    encoded_value = normalized[len(prefix) :]
    try:
        padded = encoded_value + "=" * (-len(encoded_value) % 4)
        return base64.b64decode(padded, altchars=b"-_", validate=True).decode()
    except (binascii.Error, UnicodeDecodeError):
        return normalized


def set_current_tenant(value: Any | None) -> None:
    _CURRENT_TENANT.set(None if value is None else normalize_tenant(value))


@contextlib.contextmanager
def tenant_scope(value: Any) -> Iterator[None]:
    token = _CURRENT_TENANT.set(normalize_tenant(value))
    try:
        yield
    finally:
        _CURRENT_TENANT.reset(token)


def tenant_key_for(model: Any) -> str | None:
    key = getattr(model, "__tenant_key__", None)
    return key if isinstance(key, str) and key else None


def require_tenant_for(model: Any) -> tuple[str, str] | None:
    key = tenant_key_for(model)
    if key is None:
        return None
    tenant = current_tenant()
    if tenant is None:
        raise RuntimeError(
            f"{getattr(model, '__name__', model)!s} requires a trusted tenant context"
        )
    return key, tenant


def constrain_tenant_object(value: Any) -> None:
    constraint = require_tenant_for(type(value))
    if constraint is None:
        return
    key, tenant = constraint
    supplied = getattr(value, key, None)
    if supplied is not None and str(supplied) != tenant:
        raise PermissionError(f"Client tenant override is forbidden for {key}")
    setattr(value, key, tenant)


__all__ = [
    "constrain_tenant_object",
    "current_tenant",
    "normalize_tenant",
    "qualify_tenant_identity",
    "require_tenant_for",
    "set_current_tenant",
    "tenant_key_for",
    "tenant_scope",
    "unqualify_tenant_identity",
]
