"""Shared policy context and plugin contracts."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional


@dataclass
class PolicyContext:
    request: Optional[Any] = None
    session: Optional[Any] = None
    route_spec: Optional[Any] = None
    payload: Dict[str, Any] = field(default_factory=dict)
    response_headers: Dict[str, str] = field(default_factory=dict)
    result: Any = None
    error: Optional[Exception] = None
    policy_overrides: Dict[str, Any] = field(default_factory=dict)
    lifecycle_state: Dict[str, Any] = field(default_factory=dict)
    ownership: Optional[Any] = None


class PolicyPlugin:
    """Base class for request policy plugins."""

    name: str = ""
    # Identity plugins establish the caller. They run before input validation, so
    # a rejected caller never receives field-level input errors.
    identity: bool = False

    def for_connection(self) -> "PolicyPlugin":
        """Return the plugin that checks a connection, before any call arrives on it."""

        return self

    def before(self, context: PolicyContext, config: Dict[str, Any]) -> Optional[Dict[str, str]]:
        return None

    def after(self, context: PolicyContext, config: Dict[str, Any]) -> Optional[Dict[str, str]]:
        return None

    def on_error(self, context: PolicyContext, config: Dict[str, Any]) -> Optional[Dict[str, str]]:
        return None

    def finalize(self, context: PolicyContext, config: Dict[str, Any]) -> Any:
        return None
