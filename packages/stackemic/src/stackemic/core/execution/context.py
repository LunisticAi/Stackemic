"""Per-request execution context and failure state."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from stackemic.core.contracts.config import RouteSpec
from stackemic.core.errors import StackemicError
from stackemic.core.errors.contracts import (
    DatabaseErrorMapper,
    ErrorMapper,
    NormalizedErrorMappings,
)

from ..contracts.cancellation import ExecutionCancellation
from .policies.engine import PolicyEngine


@dataclass
class RequestContext:
    """Context for a single request execution."""

    request: Optional[Any] = None
    session: Optional[Any] = None
    policy_engine: Optional[PolicyEngine] = None
    response_headers: Dict[str, str] = field(default_factory=dict)
    payload: Dict[str, Any] = field(default_factory=dict)
    route_spec: Optional[RouteSpec] = None
    failure_code: Optional[str] = None
    policy_overrides: Dict[str, Any] = field(default_factory=dict)
    error_mappings: NormalizedErrorMappings = field(default_factory=dict)
    error_mapper: ErrorMapper | None = None
    database_error_mapper: DatabaseErrorMapper | None = None
    policy_lifecycle_state: Dict[str, Any] = field(default_factory=dict)
    pre_policies_complete: bool = False
    policies_finalized: bool = False
    ownership: Optional[Any] = None
    cancellation: Optional[ExecutionCancellation] = None


@dataclass
class Result:
    """Result of pipeline execution."""

    success: bool
    data: Any = None
    error: Optional[StackemicError] = None
    status: int = 200
    headers: Dict[str, str] = field(default_factory=dict)

    @classmethod
    def ok(cls, data: Any, status: int = 200, headers: Optional[Dict[str, str]] = None) -> "Result":
        """Create a success result."""
        return cls(success=True, data=data, status=status, headers=headers or {})

    @classmethod
    def fail(cls, error: StackemicError, headers: Optional[Dict[str, str]] = None) -> "Result":
        """Create a failure result."""
        return cls(
            success=False,
            error=error,
            status=error.status,
            headers=headers or {},
        )
