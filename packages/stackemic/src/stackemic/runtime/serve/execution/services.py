"""Endpoint-triggered runtime service declarations."""

from __future__ import annotations

from typing import Any


def endpoint_service_is_lazy(
    app: Any,
    name: str,
    *,
    application_id: str | None = "root",
) -> bool:
    config = getattr(app, "config", None)
    routes = config.iter_routes() if config is not None else ()
    default_application_id = str(getattr(app, "_application_id", None) or "root")
    return any(
        name in tuple(getattr(route, "autostart", ()) or ())
        and (
            application_id is None
            or str(getattr(route, "application_id", None) or default_application_id)
            == application_id
        )
        for route in routes
    )


def register_endpoint_service(
    app: Any, name: str, service: Any, *, application_id: str = "root"
) -> None:
    runtime = getattr(app, "_runtime_root", app)
    services = getattr(runtime, "_endpoint_services", None)
    if not isinstance(services, dict):
        services = {}
        setattr(runtime, "_endpoint_services", services)
    services[(str(application_id or "root"), str(name))] = service
    if application_id == "root":
        services[str(name)] = service


__all__ = ["endpoint_service_is_lazy", "register_endpoint_service"]
