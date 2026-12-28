"""Test helpers for explicit adapter-bound entrypoint registration."""

from __future__ import annotations

from collections.abc import Iterable
from fnmatch import fnmatch
from typing import Any

from stackemic.adapters.sdk.routes import route_tags
from stackemic.transport.routes import openapi_path_template, path_parameter_names


def _resource_candidate(route_spec: Any) -> bool:
    """Keep integration fixture role selection explicit and test-local."""
    path_parameters = set(path_parameter_names(str(getattr(route_spec, "path", ""))))
    parameters = getattr(getattr(route_spec, "type_info", None), "parameters", {})
    return bool(path_parameters) and not set(parameters).difference(path_parameters)


def _resource_definition(route_spec: Any) -> dict[str, Any]:
    """Express a fixture-chosen resource through its URI."""
    path = openapi_path_template(str(getattr(route_spec, "path", ""))).lstrip("/")
    uri = f"stackemic://{path or getattr(route_spec, 'method_name', 'resource')}"
    return {"resource": uri}


def _selected_routes(
    app: Any,
    adapter_name: str,
    interface: str,
    include: Iterable[str] = (),
    exclude: Iterable[str] = (),
) -> tuple[Any, ...]:
    context = app.adapter_contexts[adapter_name]
    includes = tuple(value.lower() for value in include)
    excludes = tuple(value.lower() for value in exclude)
    selected: list[Any] = []
    for route in context.routes:
        owner = str(route.owner).lower()
        method = str(route.method_name).lower()
        tokens = (
            owner,
            method,
            f"{owner}.{method}",
            str(route.id).lower(),
            str(route.path).lower(),
            *(tag.lower() for tag in route_tags(route, interface=interface)),
        )
        if any(fnmatch(token, pattern) for token in tokens for pattern in excludes):
            continue
        if includes and not any(
            fnmatch(token, pattern) for token in tokens for pattern in includes
        ):
            continue
        selected.append(route)
    return tuple(selected)


def _access(value: str | bool | None) -> str:
    if value is True:
        return "required"
    if value is False or value is None:
        return "public"
    return str(value)


def bind_mcp(
    app: Any,
    *,
    server: str = "default",
    include: Iterable[str] = (),
    exclude: Iterable[str] = (),
    access: str | bool | None = "inherit",
    transports: tuple[str, ...] | None = None,
    workspace_roots: tuple[Any, ...] | None = None,
) -> Any:
    routes = _selected_routes(app, "fastmcp", "mcp", include, exclude)
    endpoints = {
        str(route.id): (_resource_definition(route) if _resource_candidate(route) else {})
        for route in routes
    }
    return app.fastmcp.server(
        server,
        endpoints=endpoints,
        access=_access(access),
        **({"transports": transports} if transports is not None else {}),
        **({"workspace_roots": workspace_roots} if workspace_roots is not None else {}),
    )


def bind_cli(
    app: Any,
    *,
    name: str | None = None,
    include: Iterable[str] = (),
    exclude: Iterable[str] = (),
    access: str | bool | None = "inherit",
) -> Any:
    application_name = name or app.typer.names()[0]
    routes = _selected_routes(app, "cli", "cli", include, exclude)
    return app.typer.application(
        application_name,
        endpoints={str(route.id): {} for route in routes},
        access=_access(access),
    )


__all__ = ["bind_cli", "bind_mcp"]
