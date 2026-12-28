"""One refreshable Factory's HTTP routes, matched and replaced as a unit.

Duck-typed against Starlette's routing protocol so the core SDK does not import Starlette;
each HTTP adapter passes its own ``Match`` enum and ``NoMatchFound`` error.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import replace
from typing import Any

_ROUTE_KEY = "stackemic.factory_route"

# HTTP adapters keep their live AdapterContext on their native application under this name.
CONTEXT_ATTRIBUTE = "_stackemic_adapter_context"


class FactoryRouteGroup:
    def __init__(
        self,
        factory: str,
        routes: Sequence[Any],
        *,
        match: Any,
        no_match: type[Exception],
    ) -> None:
        self.factory = factory
        self._routes: tuple[Any, ...] = tuple(routes)
        self._match = match
        self._no_match = no_match

    @property
    def routes(self) -> tuple[Any, ...]:
        return self._routes

    def replace(self, routes: Sequence[Any]) -> None:
        self._routes = tuple(routes)

    def matches(self, scope: Any) -> tuple[Any, dict[str, Any]]:
        partial: tuple[Any, dict[str, Any]] | None = None
        for route in self._routes:
            match, child_scope = route.matches(scope)
            if match == self._match.FULL:
                return match, {**child_scope, _ROUTE_KEY: route}
            if match == self._match.PARTIAL and partial is None:
                partial = (match, {**child_scope, _ROUTE_KEY: route})
        return partial if partial is not None else (self._match.NONE, {})

    async def handle(self, scope: Any, receive: Any, send: Any) -> None:
        await scope[_ROUTE_KEY].handle(scope, receive, send)

    def url_path_for(self, name: str, /, **path_params: Any) -> Any:
        for route in self._routes:
            try:
                return route.url_path_for(name, **path_params)
            except self._no_match:
                continue
        raise self._no_match(name, path_params)


def factory_route_group(routes: Iterable[Any], factory: str) -> FactoryRouteGroup:
    """Return the route group that serves one refreshable Factory."""
    for route in routes:
        if isinstance(route, FactoryRouteGroup) and route.factory == factory:
            return route
    raise LookupError(f"No route group serves Factory '{factory}'.")


class RouteGroupRefresh:
    """Replaces one Factory route group together with the context and projection describing it."""

    def __init__(
        self,
        app: Any,
        group: FactoryRouteGroup,
        routes: Sequence[Any],
        ctx: Any,
        projection: Any,
        *,
        after_commit: Callable[[], None] | None = None,
    ) -> None:
        self._app = app
        self._group = group
        self._routes = tuple(routes)
        self._ctx = ctx
        self._projection = projection
        self._after_commit = after_commit

    def commit(self) -> None:
        self._group.replace(self._routes)
        setattr(self._app, CONTEXT_ATTRIBUTE, self._ctx)
        outputs = self._ctx.bindings.owner_app.outputs
        outputs[self._ctx.output_name] = replace(
            outputs[self._ctx.output_name], projection=self._projection
        )
        if self._after_commit is not None:
            self._after_commit()

    async def announce(self) -> None:
        return None

    def discard(self) -> None:
        return None


def flatten_factory_route_groups(routes: Iterable[Any]) -> Iterator[Any]:
    for route in routes:
        if isinstance(route, FactoryRouteGroup):
            yield from route.routes
        else:
            yield route
