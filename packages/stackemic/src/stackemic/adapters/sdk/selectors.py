"""Private graph-only Stack and Factory expansion for managed endpoint selection."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from .refresh import FactoryRoutes


@dataclass(frozen=True)
class _Expansion:
    """The routes one ``"<Stack>.*"`` or ``"<Factory>.*"`` selector names."""

    kind: Literal["Stack", "Factory"]
    identity: str
    members: tuple[Any, ...]


def _resolve_expansion(ctx: Any, selector: str, label: str) -> _Expansion:
    """Resolve the name before ``.*`` to one Stack or one declared Factory of ``ctx``.

    A Stack id or a Factory key (``module.qualname``) matches exactly. Otherwise the name
    must match exactly one Stack name or Factory class name.
    """

    routes = tuple(getattr(ctx, "routes", ()) or ())
    config = getattr(ctx, "config", None)
    stack_specs = tuple(getattr(config, "stacks", {}).values()) if config is not None else ()
    factories: tuple[FactoryRoutes, ...] = tuple(getattr(ctx, "factories", ()) or ())
    for spec in stack_specs:
        if str(getattr(spec, "id", "")) == selector:
            return _stack_expansion(routes, spec)
    for factory in factories:
        if factory.key == selector:
            return _factory_expansion(routes, factory)
    stacks = [spec for spec in stack_specs if str(getattr(spec, "name", "")) == selector]
    named = [factory for factory in factories if factory.name == selector]
    if len(stacks) + len(named) > 1:
        candidates = [
            *(f"Stack {stack_id}" for stack_id in sorted(str(spec.id) for spec in stacks)),
            *(f"Factory {key}" for key in sorted(factory.key for factory in named)),
        ]
        raise ValueError(
            f"Ambiguous {label} selector '{selector}.*'; it names {', '.join(candidates)}. "
            "Use a Stack id or a Factory key (module.qualname)."
        )
    if stacks:
        return _stack_expansion(routes, stacks[0])
    if named:
        return _factory_expansion(routes, named[0])
    raise ValueError(f"Unknown {label} Stack or Factory selector {selector!r}.")


def _stack_expansion(routes: tuple[Any, ...], spec: Any) -> _Expansion:
    return _Expansion(
        kind="Stack",
        identity=str(getattr(spec, "id", "")),
        members=tuple(route for route in routes if _route_belongs_to_stack(route, spec)),
    )


def _factory_expansion(routes: tuple[Any, ...], factory: FactoryRoutes) -> _Expansion:
    return _Expansion(
        kind="Factory",
        identity=factory.key,
        members=tuple(
            route for route in routes if str(getattr(route, "id", "")) in factory.route_ids
        ),
    )


def _route_belongs_to_stack(route: Any, spec: Any) -> bool:
    scope = str(getattr(spec, "stack_scope_id", "") or "")
    if scope:
        return str(getattr(route, "stack_scope_id", "") or "") == scope
    name = str(getattr(spec, "name", "") or "")
    return not getattr(route, "stack_scope_id", None) and (
        str(getattr(route, "stack_name", "") or "") == name
    )
