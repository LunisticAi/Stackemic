"""Boot work of the access model: merge the declarations and check the names."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from stackemic.access import Access, AccessError
from stackemic.core.contracts.config import ConfigGraph
from stackemic.core.execution.policies.normalize import normalize_policies

__all__ = [
    "resolve_access_declarations",
    "validate_access_bindings",
    "validate_route_permissions",
]


def resolve_access_declarations(
    name: str, own: Access | None, contributions: Sequence[Any]
) -> Access:
    """The model of an application plus the models of the applications that it merges."""

    if own is not None and not isinstance(own, Access):
        raise TypeError("Stackemic(..., access=...) requires an Access from stackemic.access")
    access = own or Access()
    for contribution in contributions:
        if contribution.mode == "merge":
            access = access.merged_with(contribution.source.access, owner=contribution.name)
    return access


def validate_route_permissions(graph: ConfigGraph, access: Access) -> None:
    """Refuse a route that names a permission which the application does not declare."""

    for route in graph.iter_routes():
        auth = normalize_policies(getattr(route.options, "policies", {}) or {}).get("auth") or {}
        for name in auth.get("permissions") or ():
            if name not in access.vocabulary:
                raise AccessError(
                    f"Route {route.id} needs permission {name!r}, which Stackemic(access=...) "
                    f"does not declare. Declared permissions: {', '.join(sorted(access.vocabulary))}"
                )


def validate_access_bindings(instance: Any) -> None:
    """Check every permission name that the built application uses."""

    validate_route_permissions(instance.config, instance.access)
    tasks = getattr(instance, "network_tasks", None)
    for entry in tasks.entries if tasks is not None else ():
        if entry.permission is not None and entry.permission not in instance.access.vocabulary:
            raise AccessError(
                f"Network task {entry.lease_name} needs permission {entry.permission!r}, "
                "which Stackemic(access=...) does not declare"
            )
