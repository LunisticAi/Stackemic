from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from ...core.contracts.config import RouteSpec
from ...core.contracts.interfaces import InterfaceDeclaration, InterfaceSurfaceDeclaration


@dataclass(frozen=True)
class ResolvedInterfaceRoute:
    route: RouteSpec
    declaration: InterfaceDeclaration


@dataclass(frozen=True)
class ResolvedInterfaceSurface:
    declaration: InterfaceSurfaceDeclaration
    routes: tuple[RouteSpec, ...]
    explicit: bool


def resolve_interface_routes(
    routes: Iterable[RouteSpec],
) -> dict[str, tuple[ResolvedInterfaceRoute, ...]]:
    resolved: dict[str, list[ResolvedInterfaceRoute]] = {}
    for route in routes:
        for interface, declarations in dict(getattr(route, "interfaces", {}) or {}).items():
            for declaration in declarations:
                resolved.setdefault(interface, []).append(
                    ResolvedInterfaceRoute(route=route, declaration=declaration)
                )
    return {interface: tuple(values) for interface, values in resolved.items()}


def interface_routes_for(ctx: Any, interface: str) -> tuple[ResolvedInterfaceRoute, ...]:
    configured = getattr(ctx, "interface_routes", None)
    if isinstance(configured, Mapping) and interface in configured:
        return tuple(configured[interface])
    return resolve_interface_routes(tuple(getattr(ctx, "routes", ()) or ())).get(interface, ())


def _implicit_surface_kind(interface: str) -> str:
    return {"cli": "application", "mcp": "server"}.get(interface, "surface")


def resolve_interface_surfaces(
    declarations: Iterable[InterfaceSurfaceDeclaration],
    routes: Iterable[RouteSpec],
    *,
    strict_interfaces: Sequence[str] = (),
) -> dict[str, tuple[ResolvedInterfaceSurface, ...]]:
    route_values = tuple(routes)
    strict = {str(interface).strip().lower() for interface in strict_interfaces}
    explicit_by_interface: dict[str, dict[str, InterfaceSurfaceDeclaration]] = {}
    identities: dict[tuple[str, str, str], InterfaceSurfaceDeclaration] = {}
    for declaration in declarations:
        if not isinstance(declaration, InterfaceSurfaceDeclaration):
            raise TypeError("Root interfaces must contain InterfaceSurfaceDeclaration values.")
        identity = (declaration.interface, declaration.kind, declaration.target)
        previous = identities.get(identity)
        if previous is not None:
            if previous != declaration:
                raise ValueError(
                    "Conflicting root interface surface "
                    f"'{declaration.interface}:{declaration.kind}:{declaration.target}'."
                )
            continue
        identities[identity] = declaration
        by_target = explicit_by_interface.setdefault(declaration.interface, {})
        if declaration.target in by_target:
            raise ValueError(
                "Root interface surface targets must be unique within an interface: "
                f"'{declaration.interface}:{declaration.target}'."
            )
        by_target[declaration.target] = declaration

    memberships: dict[str, dict[str, list[RouteSpec]]] = {}
    for route in route_values:
        for interface, route_declarations in dict(getattr(route, "interfaces", {}) or {}).items():
            for route_declaration in route_declarations:
                target_routes = memberships.setdefault(interface, {}).setdefault(
                    route_declaration.target, []
                )
                if route not in target_routes:
                    target_routes.append(route)

    resolved: dict[str, list[ResolvedInterfaceSurface]] = {}
    interfaces = set(explicit_by_interface) | set(memberships)
    for interface in sorted(interfaces):
        explicit = explicit_by_interface.get(interface, {})
        member_targets = memberships.get(interface, {})
        if interface in strict and member_targets and not explicit:
            target = sorted(member_targets)[0]
            raise ValueError(
                f"Endpoint interface '{interface}' requires an explicit root surface '{target}'."
            )
        unknown = sorted(set(member_targets) - set(explicit)) if explicit else []
        if unknown:
            raise ValueError(
                f"Endpoint interface '{interface}' targets undeclared root surface '{unknown[0]}'."
            )
        declarations_by_target = dict(explicit)
        if not explicit:
            declarations_by_target = {
                target: InterfaceSurfaceDeclaration(
                    interface,
                    _implicit_surface_kind(interface),
                    target,
                )
                for target in member_targets
            }
        for target, declaration in declarations_by_target.items():
            resolved.setdefault(interface, []).append(
                ResolvedInterfaceSurface(
                    declaration=declaration,
                    routes=tuple(member_targets.get(target, ())),
                    explicit=bool(explicit),
                )
            )
    return {interface: tuple(values) for interface, values in resolved.items()}


_RETIRED_INTERFACE_BUILDERS = {
    "cli": "api.typer.application(...)",
    "mcp": "api.fastmcp.server(...)",
}


def reject_retired_interface_declarations(
    interface_routes: Mapping[str, tuple[ResolvedInterfaceRoute, ...]],
    interface_surfaces: Mapping[str, tuple[ResolvedInterfaceSurface, ...]],
) -> None:
    """Reject retired cli/mcp graph declarations before adapter build.

    The bound builders are the only supported projection path for CLI and MCP
    surfaces; every other interface namespace keeps resolving unchanged.
    """

    for interface in sorted(set(interface_routes) | set(interface_surfaces)):
        builder = _RETIRED_INTERFACE_BUILDERS.get(interface)
        if builder is None:
            continue
        resolved = interface_routes.get(interface) or ()
        if resolved:
            route_id = str(getattr(resolved[0].route, "id", "") or "")
            raise ValueError(
                f"Interface declaration '{interface}' on route '{route_id}' is not "
                f"supported; build this surface with {builder} and endpoint dictionaries."
            )
        surfaces = interface_surfaces.get(interface) or ()
        if surfaces:
            target = str(surfaces[0].declaration.target)
            raise ValueError(
                f"Interface surface '{interface}:{target}' is not supported; build this "
                f"surface with {builder} and endpoint dictionaries."
            )


def interface_surfaces_for(ctx: Any, interface: str) -> tuple[ResolvedInterfaceSurface, ...]:
    configured = getattr(ctx, "interface_surfaces", None)
    if isinstance(configured, Mapping) and interface in configured:
        return tuple(configured[interface])
    config = getattr(ctx, "config", None)
    roots = tuple(getattr(config, "interface_surfaces", ()) or ())
    routes = tuple(getattr(ctx, "routes", ()) or ())
    return resolve_interface_surfaces(
        roots,
        routes,
    ).get(interface, ())


__all__ = [
    "ResolvedInterfaceRoute",
    "ResolvedInterfaceSurface",
    "interface_routes_for",
    "interface_surfaces_for",
    "reject_retired_interface_declarations",
    "resolve_interface_routes",
    "resolve_interface_surfaces",
]
