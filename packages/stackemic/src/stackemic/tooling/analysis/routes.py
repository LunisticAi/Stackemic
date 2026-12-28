from __future__ import annotations

from stackemic.transport.routes import path_parameter_names

from .types import SourceMethod, SourceModel, magic_map


def extract_route_placeholders(route: str | None) -> tuple[str, ...]:
    return path_parameter_names(route)


def resolve_static_route_base(model: SourceModel) -> str:
    magic = magic_map(model)
    if "__route__" in magic and isinstance(magic["__route__"].value, str):
        return str(magic["__route__"].value)
    if "__tablename__" in magic and isinstance(magic["__tablename__"].value, str):
        return str(magic["__tablename__"].value)
    return model.name.lower()


def resolve_static_route_path(model: SourceModel, method: SourceMethod) -> str:
    base = resolve_static_route_base(model).strip("/")
    route = resolve_route_from_method(method)
    if route and not str(route).startswith("/"):
        route = f"/{route}"

    if route == "":
        return f"/{base}" if base else "/"
    if route.startswith("/"):
        return f"/{base}{route}" if base else route
    return f"/{base}/{route}"


def resolve_application_route_path(transport_path: str, base_url: str) -> str:
    """Remove the configured transport prefix from a canonical route path."""
    path = f"/{str(transport_path).strip('/')}" if transport_path != "/" else "/"
    prefix = f"/{str(base_url).strip('/')}" if str(base_url).strip("/") else ""
    if not prefix:
        return path
    if path == prefix:
        return "/"
    if not path.startswith(f"{prefix}/"):
        raise ValueError(f"transport route '{transport_path}' is outside base_url '{base_url}'")
    return path[len(prefix) :]


def resolve_route_from_method(method: SourceMethod) -> str:
    def _clean(value: object | None) -> str:
        if value is None:
            return ""
        return str(value).strip().strip("\"'")

    for decorator in method.decorators:
        if decorator.name.upper() in {
            "GET",
            "POST",
            "PUT",
            "PATCH",
            "DELETE",
            "OPTIONS",
            "TRACE",
        }:
            if decorator.route is not None:
                return _clean(decorator.route)
            if decorator.kwargs:
                for key, value in decorator.kwargs:
                    if key == "route" and value is not None:
                        return _clean(value)
            if decorator.args:
                return _clean(decorator.args[0])
            return (
                ""
                if method.name.lower() in {"get", "post", "put", "patch", "delete"}
                else f"/{method.name}"
            )
    return f"/{method.name}"


def normalize_authored_route(route: object | None, method_name: str) -> str:
    if route is None:
        return (
            "" if method_name.lower() in {"get", "post", "put", "patch", "delete"} else method_name
        )
    if not isinstance(route, str):
        raise ValueError(f"authored route for '{method_name}' must be a string or null")
    return route.strip().strip("/")


def resolve_authored_route(method: SourceMethod) -> str:
    return normalize_authored_route(resolve_route_from_method(method), method.name)
