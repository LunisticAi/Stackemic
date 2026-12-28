"""Stackemic Core - Foundation types and utilities."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .._lazy_exports import lazy_exports

if TYPE_CHECKING:
    from .context.capabilities import (
        AuthCapability,
        EndpointCapabilities,
        RuntimeCapability,
        RuntimeCapabilityUnavailable,
    )
    from .context.endpoint import EndpointContext
    from .context.values import ContextBuildError, Ctx, to_ctx
    from .contracts.config import ConfigGraph, FieldSpec, ModelSpec, RouteSpec, StackSpec
    from .errors import (
        ConcurrencyLimitError,
        ConflictError,
        DatabaseBusyError,
        DatabasePoolExhaustedError,
        ErrorDetail,
        NotFoundError,
        PermissionDeniedError,
        RateLimitError,
        RequestTimeoutError,
        StackemicError,
        ValidationError,
    )
    from .session import Session

_EXPORTS = {
    "AuthCapability": ".context.capabilities:AuthCapability",
    "EndpointCapabilities": ".context.capabilities:EndpointCapabilities",
    "RuntimeCapability": ".context.capabilities:RuntimeCapability",
    "RuntimeCapabilityUnavailable": ".context.capabilities:RuntimeCapabilityUnavailable",
    "EndpointContext": ".context.endpoint:EndpointContext",
    "ContextBuildError": ".context.values:ContextBuildError",
    "Ctx": ".context.values:Ctx",
    "to_ctx": ".context.values:to_ctx",
    "ConfigGraph": ".contracts.config:ConfigGraph",
    "FieldSpec": ".contracts.config:FieldSpec",
    "ModelSpec": ".contracts.config:ModelSpec",
    "RouteSpec": ".contracts.config:RouteSpec",
    "StackSpec": ".contracts.config:StackSpec",
    "ConcurrencyLimitError": ".errors:ConcurrencyLimitError",
    "ConflictError": ".errors:ConflictError",
    "DatabaseBusyError": ".errors:DatabaseBusyError",
    "DatabasePoolExhaustedError": ".errors:DatabasePoolExhaustedError",
    "ErrorDetail": ".errors:ErrorDetail",
    "NotFoundError": ".errors:NotFoundError",
    "PermissionDeniedError": ".errors:PermissionDeniedError",
    "RateLimitError": ".errors:RateLimitError",
    "RequestTimeoutError": ".errors:RequestTimeoutError",
    "StackemicError": ".errors:StackemicError",
    "ValidationError": ".errors:ValidationError",
    "Session": ".session:Session",
}

__all__ = [
    "ErrorDetail",
    "StackemicError",
    "NotFoundError",
    "ConflictError",
    "ConcurrencyLimitError",
    "DatabaseBusyError",
    "DatabasePoolExhaustedError",
    "RateLimitError",
    "RequestTimeoutError",
    "ValidationError",
    "PermissionDeniedError",
    "Session",
    "ConfigGraph",
    "FieldSpec",
    "RouteSpec",
    "ModelSpec",
    "StackSpec",
    "RuntimeCapability",
    "RuntimeCapabilityUnavailable",
    "AuthCapability",
    "EndpointCapabilities",
    "EndpointContext",
    "Ctx",
    "to_ctx",
    "ContextBuildError",
]

__getattr__, __dir__ = lazy_exports(__name__, _EXPORTS)
