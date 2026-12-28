"""Stack runtime interface binding."""

from __future__ import annotations

import inspect
from typing import Any, Callable, Dict, Tuple, Type

from ..context.endpoint import (
    EndpointContext,
    clear_current_endpoint_context,
    get_current_endpoint_context,
    set_current_endpoint_context,
)
from ..models.decorators import endpoint_original
from ..models.namespaces import derive_namespace_alias
from ..session.proxy import nested_endpoint_call


class StackMethodNamespace:
    """Lightweight namespace proxy for Stack interface trees."""

    def __init__(self, stack_obj: Any, prefix: str):
        self._stack_obj = stack_obj
        self._prefix = prefix

    def __getattr__(self, name: str) -> Any:
        target_name = f"{self._prefix}_{name}"
        if hasattr(self._stack_obj, target_name):
            return getattr(self._stack_obj, target_name)
        raise AttributeError(f"Namespace '{self._prefix}' has no endpoint '{name}'")


class StackInterfaceMixin:
    """Binds primary and companion endpoint methods onto stack instances."""

    _interface_methods: Dict[str, Callable[..., Any]]

    def _restore_endpoint_context(self, previous: EndpointContext | None) -> None:
        if previous is None:
            clear_current_endpoint_context()
            return
        set_current_endpoint_context(previous)

    def _bind_current_endpoint_context(self, context: Any) -> EndpointContext | None:
        previous = get_current_endpoint_context()
        if isinstance(context, EndpointContext):
            set_current_endpoint_context(context)
        return previous

    def _resolve_endpoint_context(
        self, args: Tuple[Any, ...]
    ) -> Tuple[EndpointContext, Tuple[Any, ...]]:
        if args and isinstance(args[0], EndpointContext):
            return args[0], args[1:]

        context = self._stack_context or get_current_endpoint_context()
        if context is None:
            raise RuntimeError("Stack interface endpoint calls require an active endpoint context.")
        return context, args

    def _bind_interface_method(self, method: Callable[..., Any]) -> Callable[..., Any]:
        if inspect.iscoroutinefunction(method):

            async def _async_call(*args: Any, **kwargs: Any) -> Any:
                context, remaining = self._resolve_endpoint_context(args)
                previous = self._bind_current_endpoint_context(context)
                try:
                    with nested_endpoint_call():
                        return await method(context, *remaining, **kwargs)
                finally:
                    self._restore_endpoint_context(previous)

            return _async_call

        def _sync_call(*args: Any, **kwargs: Any) -> Any:
            context, remaining = self._resolve_endpoint_context(args)
            previous = self._bind_current_endpoint_context(context)
            try:
                with nested_endpoint_call():
                    return method(context, *remaining, **kwargs)
            finally:
                self._restore_endpoint_context(previous)

        return _sync_call

    def _safe_attach(self, name: str, value: Any) -> None:
        if not name or name.startswith("_"):
            return
        if name in self.__dict__:
            return
        setattr(self, name, value)

    def _attach_namespace(self, prefix: str) -> None:
        namespace = StackMethodNamespace(self, prefix)
        self._safe_attach(prefix, namespace)

        if prefix.endswith("s"):
            singular = prefix[:-1]
            if singular:
                self._safe_attach(singular, namespace)
        else:
            self._safe_attach(f"{prefix}s", namespace)

    def _attach_flat_aliases(
        self, prefix: str, method_name: str, bound_method: Callable[..., Any]
    ) -> None:
        alias_names = {f"{prefix}_{method_name}"}
        if prefix.endswith("s"):
            singular = prefix[:-1]
            if singular:
                alias_names.add(f"{singular}_{method_name}")
        else:
            alias_names.add(f"{prefix}s_{method_name}")

        for alias in alias_names:
            self._interface_methods[alias] = bound_method
            self._safe_attach(alias, bound_method)

    def _attach_model_interface(self, model_cls: Type[Any], *, primary: bool) -> None:
        http_methods = {}
        if hasattr(model_cls, "get_http_methods"):
            http_methods = model_cls.get_http_methods()
        if not isinstance(http_methods, dict):
            http_methods = {}

        if not http_methods:
            return

        prefix = derive_namespace_alias(model_cls)
        if not primary:
            self._attach_namespace(prefix)

        for method_name in http_methods:
            target = getattr(model_cls, method_name, None)
            if not callable(target):
                continue
            target = endpoint_original(target)

            bound_method = self._bind_interface_method(target)
            if primary:
                self._interface_methods[method_name] = bound_method
                self._safe_attach(method_name, bound_method)
                continue

            self._attach_flat_aliases(prefix, method_name, bound_method)

    def _build_interface_tree(self) -> None:
        primary_model = self.get_primary_basemodel()

        for model_cls in tuple(getattr(self.__class__, "_regular_models", ())):
            self._attach_model_interface(
                model_cls,
                primary=(primary_model is not None and model_cls is primary_model),
            )

        for constellation_cls in tuple(getattr(self.__class__, "_constellations", ())):
            self._attach_model_interface(constellation_cls, primary=False)

    def __getattr__(self, name: str) -> Any:
        methods = self.__dict__.get("_interface_methods", {})
        if name in methods:
            return methods[name]
        raise AttributeError(f"'{self.__class__.__name__}' has no attribute '{name}'")
