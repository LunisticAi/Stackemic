"""In-process Stackemic stack execution facade."""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Mapping

from stackemic.core.contracts.config import RouteSpec
from stackemic.core.models.namespaces import derive_namespace_alias
from stackemic.core.stacks import Stack


class InProcessStackFacade:
    """App-bound stack interface that dispatches through Stackemic's executor."""

    def __init__(
        self,
        app: Any,
        stack_cls: type[Any],
        *,
        async_mode: bool = False,
        invoke: Callable[[RouteSpec, dict[str, Any]], Awaitable[Any]] | None = None,
        principal: Any = None,
    ) -> None:
        if not isinstance(stack_cls, type):
            raise TypeError("Stackemic.stack(...) expects a Stack or model class.")
        self._app = app
        self._stack_cls = _normalize_stack_cls(stack_cls)
        self._async_mode = async_mode
        self._invoke = invoke
        self._principal = principal
        self._methods: dict[str, Any] = {}
        self._build_interface_tree()

    def _build_interface_tree(self) -> None:
        primary = _primary_model(self._stack_cls)
        seen_owners: set[str] = set()

        for model_cls in _regular_models(self._stack_cls):
            if not isinstance(model_cls, type) or model_cls.__name__ == "BaseModel":
                continue
            seen_owners.add(model_cls.__name__)
            self._attach_owner(model_cls, primary=(model_cls is primary))

        for constellation_cls in _constellations(self._stack_cls):
            if not isinstance(constellation_cls, type):
                continue
            seen_owners.add(constellation_cls.__name__)
            self._attach_owner(constellation_cls, primary=False)

        if self._stack_cls.__name__ not in seen_owners:
            self._attach_owner(self._stack_cls, primary=True)

    def _attach_owner(self, model_cls: type[Any], *, primary: bool) -> None:
        routes = self._routes_for_owner(model_cls)
        if not routes:
            return
        methods = {route.method_name: self._method_for(route) for route in routes}
        if primary:
            for name, method in methods.items():
                self._safe_attach(name, method)
            return

        prefix = derive_namespace_alias(model_cls)
        namespace = _InProcessStackNamespace(prefix=prefix, methods=methods)
        self._safe_attach(prefix, namespace)
        alternate_prefix = prefix[:-1] if prefix.endswith("s") else f"{prefix}s"
        self._safe_attach(alternate_prefix, namespace)
        for name, method in methods.items():
            self._safe_attach(f"{prefix}_{name}", method)
            self._safe_attach(f"{alternate_prefix}_{name}", method)

    def _safe_attach(self, name: str, value: Any) -> None:
        if not name or name.startswith("_") or name in self.__dict__:
            return
        self._methods[name] = value
        setattr(self, name, value)

    def _routes_for_owner(self, owner: type[Any]) -> tuple[RouteSpec, ...]:
        scope_id = getattr(self._stack_cls, "_stack_scope_id", None)
        candidates = [
            route
            for route in self._app.config.routes
            if _route_belongs_to_owner(route, owner)
            and _route_matches_stack(route, self._stack_cls, scope_id)
        ]
        return tuple(sorted(candidates, key=lambda route: route.method_name))

    def _method_for(self, route_spec: RouteSpec) -> Any:
        if self._invoke is not None:
            invoke = self._invoke

            def _invoked(**kwargs: Any) -> Any:
                return invoke(route_spec, kwargs)

            return _invoked

        if self._async_mode:

            async def _async_method(**kwargs: Any) -> Any:
                return await self._app._managed_execution.invoke_route(
                    route_spec, kwargs, principal=self._principal
                )

            return _async_method

        def _sync_method(**kwargs: Any) -> Any:
            return self._app._managed_execution.run_route(
                route_spec, kwargs, principal=self._principal
            )

        return _sync_method

    def __getattr__(self, name: str) -> Any:
        if name in self._methods:
            return self._methods[name]
        raise AttributeError(f"'{self.__class__.__name__}' has no attribute '{name}'")


class _InProcessStackNamespace:
    def __init__(self, *, prefix: str, methods: Mapping[str, Any]) -> None:
        self._prefix = prefix
        self._methods = dict(methods)
        for name, method in methods.items():
            setattr(self, name, method)

    def __getattr__(self, name: str) -> Any:
        if name in self._methods:
            return self._methods[name]
        raise AttributeError(f"Namespace '{self._prefix}' has no endpoint '{name}'")


def _normalize_stack_cls(stack_cls: type[Any]) -> type[Any]:
    if hasattr(stack_cls, "get_primary_basemodel") and hasattr(stack_cls, "_factory_models"):
        return stack_cls
    return Stack(stack_cls)


def _primary_model(stack_cls: type[Any]) -> type[Any] | None:
    get_primary = getattr(stack_cls, "get_primary_basemodel", None)
    primary = get_primary() if callable(get_primary) else None
    return primary if isinstance(primary, type) else None


def _regular_models(stack_cls: type[Any]) -> tuple[type[Any], ...]:
    return tuple(
        model for model in getattr(stack_cls, "_regular_models", ()) if isinstance(model, type)
    )


def _constellations(stack_cls: type[Any]) -> tuple[type[Any], ...]:
    return tuple(
        model for model in getattr(stack_cls, "_constellations", ()) if isinstance(model, type)
    )


def _route_belongs_to_owner(route: RouteSpec, owner: type[Any]) -> bool:
    qualified = route.owner_qualified_name
    if qualified:
        return qualified == f"{owner.__module__}.{owner.__qualname__}"
    return route.owner == owner.__name__


def _route_matches_stack(route: RouteSpec, stack_cls: type[Any], scope_id: Any) -> bool:
    if scope_id is None:
        return True
    if route.stack_scope_id == scope_id:
        return True
    return route.stack_class == stack_cls.__name__


__all__ = ["InProcessStackFacade"]
