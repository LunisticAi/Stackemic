"""Shared endpoint access resolution and minimal policy overrides.

One ``inherit``/``required``/``public`` contract for every managed endpoint.
Layers are given from the widest to the narrowest; the narrowest explicit
decision wins; ``inherit`` keeps the decision of the wider layers. The route
source policy is the widest layer, followed by the builder access default. A
fully inherited route keeps its source policy and emits no overrides. Only
explicit projection decisions emit policy overrides; native MCP auth callables
stay native options and never enter this contract.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

_ACCESS_VALUES = frozenset({"inherit", "required", "public"})


@dataclass(frozen=True)
class ResolvedEndpointAccess:
    """Effective access for one endpoint plus the minimal policy overrides.

    ``access`` is always concrete (``required`` or ``public``). Explicit
    projection decisions emit ``policy_overrides``; a fully inherited route
    keeps its source policy and emits none.
    """

    access: str
    policy_overrides: Mapping[str, Any] = field(default_factory=dict)


def resolve_endpoint_access(
    builder_access: str,
    *authored: Mapping[str, Any],
    route: Any,
    interface: str,
    surface_name: str,
    selector: str | None = None,
) -> ResolvedEndpointAccess:
    """Resolve effective access from the builder, the endpoint layers, and the route policy.

    ``required`` on the builder or on the endpoint always wins, so neither opens what the
    other closes. Among the endpoint layers, the narrowest decision counts.
    """

    context = str(selector or getattr(route, "id", "") or "<unknown>")
    builder = _validate_access_value(
        builder_access, "builder access", interface, surface_name, context
    )
    endpoint = "inherit"
    for layer in authored:
        if "access" not in layer:
            continue
        decision = _validate_access_value(
            layer["access"], "access", interface, surface_name, context
        )
        if decision != "inherit":
            endpoint = decision

    decisions = {builder, endpoint}
    if "required" in decisions:
        return _explicit("required")
    if "public" in decisions:
        return _explicit("public")

    return ResolvedEndpointAccess(_route_access(route), {})


def endpoint_policy_overrides(access: str) -> dict[str, Any]:
    """Minimal route policy overrides emitted for an explicit access decision."""

    if access == "required":
        return {"auth": {"enabled": True, "required": True}}
    if access == "public":
        return {"auth": {"enabled": False, "required": False}}
    if access == "inherit":
        return {}
    raise ValueError(f"Access must be inherit, required, or public, not {access!r}.")


def _explicit(access: str) -> ResolvedEndpointAccess:
    return ResolvedEndpointAccess(access, endpoint_policy_overrides(access))


def _route_access(route: Any) -> str:
    options = getattr(route, "options", None)
    policies = getattr(options, "policies", None)
    auth_policy = policies.get("auth") if isinstance(policies, Mapping) else None
    if isinstance(auth_policy, Mapping):
        enabled = auth_policy.get("enabled")
        if enabled is False:
            return "public"
        if enabled is True:
            return "required" if auth_policy.get("required", True) else "public"
    return "public"


def _validate_access_value(
    value: Any, label: str, interface: str, surface_name: str, context: str
) -> str:
    if isinstance(value, bool) or not isinstance(value, str):
        raise TypeError(
            f"{interface} surface {surface_name!r} endpoint {context!r} {label} must be "
            f"inherit, required, or public, not {type(value).__name__}."
        )
    if value not in _ACCESS_VALUES:
        raise ValueError(
            f"{interface} surface {surface_name!r} endpoint {context!r} {label} must be "
            f"inherit, required, or public, not {value!r}."
        )
    return value
