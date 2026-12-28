from __future__ import annotations

import threading
from typing import Any, Dict, Iterable, Optional, Type, get_type_hints

from ..context.endpoint import EndpointContext, get_current_endpoint_context
from ..factories.context import is_template_capture_active
from ..factories.dynamic import DynamicStackImport
from .stack import Stack

_ARTEFACT_ID_COUNTER = 0
_ARTEFACT_ID_LOCK = threading.Lock()


def _is_stack_like(value: Any) -> bool:
    return (
        isinstance(value, type)
        and hasattr(value, "_factory_models")
        and hasattr(value, "get_config")
        and callable(getattr(value, "get_config"))
    )


def _is_vector_model_class(value: Any) -> bool:
    try:
        from ...vectors.model import VectorModel
    except ImportError:
        return False
    return isinstance(value, type) and issubclass(value, VectorModel) and value is not VectorModel


def _stack_with_vector_primary_base(stack_cls: Type, primary: Type) -> Type:
    if not _is_vector_model_class(primary) or issubclass(stack_cls, primary):
        return stack_cls
    return type(
        f"{stack_cls.__name__}_{primary.__name__}VectorBase",
        (stack_cls, primary),
        {
            "__module__": getattr(primary, "__module__", __name__),
            "__qualname__": f"{stack_cls.__name__}_{primary.__name__}VectorBase",
        },
    )


class _ArtefactDispatch:
    def __init__(self, artefact_cls: Type, filters: Dict[str, str], method_name: str):
        self._artefact_cls = artefact_cls
        self._filters = filters
        self._method_name = method_name

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        ctx: Optional[EndpointContext] = None
        remaining_args = args
        if args and isinstance(args[0], EndpointContext):
            ctx = args[0]
            remaining_args = args[1:]
        if ctx is None:
            ctx = get_current_endpoint_context()
        if ctx is None:
            raise RuntimeError(
                "where() requires an active endpoint context. "
                "Ensure the call is within a request handler."
            )

        app = ctx.app
        if app is None:
            raise RuntimeError(
                "where() requires a bound app in the endpoint context. "
                "Ensure the context was created by a Stackemic app instance."
            )

        artefact_meta: Optional[Dict[str, Any]] = getattr(
            self._artefact_cls, "__stackemic_artefact__", None
        )
        if artefact_meta is None:
            raise RuntimeError(
                f"where() target {self._artefact_cls.__name__} is not an Artefact class."
            )

        artefact_id = artefact_meta.get("artefact_id")

        catalog = getattr(app, "_artefact_catalog", None)
        expanded_stacks = (
            catalog.resolve(self._artefact_cls)
            if catalog is not None and hasattr(catalog, "resolve")
            else None
        )
        if not expanded_stacks:
            expanded_stacks = getattr(app, "_stacks", []) or []
        if not expanded_stacks:
            raise RuntimeError(
                f"where[{self._artefact_cls.__name__}] found no expanded stacks in the active app."
            )

        candidates = []
        for stack_cls in expanded_stacks:
            art_meta = getattr(stack_cls, "__stackemic_artefact__", None)
            if art_meta is None:
                continue
            if art_meta.get("artefact_id") != artefact_id:
                continue

            if self._matches(stack_cls):
                candidates.append(stack_cls)

        if not candidates:
            raise RuntimeError(
                f"where[{self._artefact_cls.__name__}] found no generated "
                f"artefact stack matching filters {self._filters}."
            )
        if len(candidates) > 1:
            raise RuntimeError(
                f"where[{self._artefact_cls.__name__}] found {len(candidates)} "
                f"generated artefact stacks matching filters {self._filters}. "
                "Refine the where() clause to be more specific."
            )

        stack_cls = candidates[0]
        endpoint_method = getattr(stack_cls, self._method_name, None)
        if endpoint_method is None:
            raise RuntimeError(
                f"where resolved {stack_cls.__name__} but it has no method '{self._method_name}'."
            )

        return endpoint_method(ctx, *remaining_args, **kwargs)

    def _matches(
        self,
        stack_cls: Type,
    ) -> bool:
        generated_meta = getattr(stack_cls, "__stackemic_artefact__", {}) or {}
        selector_values = generated_meta.get("selector_values", {}) or {}
        row_fields = set(generated_meta.get("row_fields", ()) or ())
        for filter_key, filter_value in self._filters.items():
            expected = str(filter_value)
            if filter_key in selector_values and str(selector_values[filter_key]) == expected:
                continue
            if filter_key in row_fields:
                raise RuntimeError(
                    f"where[{self._artefact_cls.__name__}] cannot filter on "
                    f"'{filter_key}' because it is persisted row data, not a "
                    "static factory selector. Filter by fields whose values are "
                    "known during factory expansion."
                )
            return False
        return True


class _ArtefactWhere:
    def __init__(self, artefact_cls: Type, filters: Dict[str, str]):
        self._artefact_cls = artefact_cls
        self._filters = filters

    def __getattr__(self, method_name: str) -> _ArtefactDispatch:
        if method_name.startswith("_"):
            raise AttributeError(method_name)
        return _ArtefactDispatch(self._artefact_cls, self._filters, method_name)


def Artefact(
    primary: Type,
    *items: Any,
    hotswap: bool = False,
    parents: Iterable[Type] = (),
    constellations: Iterable[Type] = (),
    plugins: Iterable[Any] = (),
    namespace_collision_policy: str = "error",
) -> Type:
    global _ARTEFACT_ID_COUNTER
    with _ARTEFACT_ID_LOCK:
        _ARTEFACT_ID_COUNTER += 1
        artefact_id = _ARTEFACT_ID_COUNTER

    if isinstance(primary, DynamicStackImport):
        if not is_template_capture_active():
            raise RuntimeError("Artefact(dynamic(...)) is only valid inside a Factory body.")

        base_meta: Dict[str, Any] = {
            "artefact_id": artefact_id,
            "hotswap": hotswap,
            "factory_name": None,
            "template_name": None,
            "generated_fingerprint": None,
        }

        class _ArtefactBase:  # type: ignore[valid-type]
            __stackemic_artefact__ = dict(base_meta)
            __stackemic_dynamic_import__ = primary
            __stackemic_dynamic_import_options__ = {
                "hotswap": bool(hotswap),
                "items": tuple(items),
                "parents": tuple(parents),
                "constellations": tuple(constellations),
                "plugins": tuple(plugins),
                "namespace_collision_policy": namespace_collision_policy,
            }
            _factory_models = ()

            def __init_subclass__(
                cls,
                *,
                hotswap: bool | None = None,
                **kwargs: Any,
            ) -> None:
                super().__init_subclass__(**kwargs)
                inherited = dict(getattr(cls, "__stackemic_artefact__", base_meta) or {})
                if hotswap is not None:
                    inherited["hotswap"] = bool(hotswap)
                if inherited.get("template_name") is None:
                    inherited["template_name"] = cls.__name__
                cls.__stackemic_artefact__ = inherited

            @classmethod
            def where(cls, **filters: str) -> _ArtefactWhere:
                valid_fields = {
                    name
                    for name in get_type_hints(cls)
                    if not name.startswith("_") and name != "id"
                }
                for filter_key in filters:
                    if filter_key not in valid_fields:
                        raise TypeError(
                            f"where() filter '{filter_key}' is not a field on "
                            f"{cls.__name__}. Valid filters: {', '.join(sorted(valid_fields))}"
                        )
                return _ArtefactWhere(cls, filters)

        _ArtefactBase.__name__ = f"Artefact_{getattr(primary, '__name__', 'Model')}_{artefact_id}"
        _ArtefactBase.__qualname__ = _ArtefactBase.__name__
        _ArtefactBase.__module__ = getattr(primary, "__module__", __name__)
        return _ArtefactBase

    if _is_stack_like(primary):
        stack_cls = primary
        if items or tuple(parents) or tuple(constellations) or tuple(plugins):
            raise TypeError(
                "Artefact(Stack(...), ...) does not accept extra stack components; "
                "compose them in the imported Stack before wrapping it."
            )
    else:
        stack_cls = Stack(
            primary,
            *items,
            parents=parents,
            constellations=constellations,
            plugins=plugins,
            namespace_collision_policy=namespace_collision_policy,
        )

    stack_cls = _stack_with_vector_primary_base(stack_cls, primary)

    base_meta: Dict[str, Any] = {  # type: ignore[no-redef]
        "artefact_id": artefact_id,
        "hotswap": hotswap,
        "factory_name": None,
        "template_name": None,
        "generated_fingerprint": None,
    }

    class _ArtefactBase(stack_cls):  # type: ignore[misc, no-redef, valid-type]
        __stackemic_artefact__ = dict(base_meta)

        def __init_subclass__(
            cls,
            *,
            hotswap: bool | None = None,
            **kwargs: Any,
        ) -> None:
            super().__init_subclass__(**kwargs)
            inherited = dict(getattr(cls, "__stackemic_artefact__", base_meta) or {})
            if hotswap is not None:
                inherited["hotswap"] = bool(hotswap)
            if inherited.get("template_name") is None:
                inherited["template_name"] = cls.__name__
            cls.__stackemic_artefact__ = inherited

        @classmethod
        def where(cls, **filters: str) -> _ArtefactWhere:
            valid_fields = {
                name for name in get_type_hints(cls) if not name.startswith("_") and name != "id"
            }
            for filter_key in filters:
                if filter_key not in valid_fields:
                    raise TypeError(
                        f"where() filter '{filter_key}' is not a field on "
                        f"{cls.__name__}. Valid filters: {', '.join(sorted(valid_fields))}"
                    )
            return _ArtefactWhere(cls, filters)

    _ArtefactBase.__name__ = f"Artefact_{getattr(primary, '__name__', 'Model')}_{artefact_id}"
    _ArtefactBase.__qualname__ = _ArtefactBase.__name__
    _ArtefactBase.__module__ = getattr(primary, "__module__", __name__)
    return _ArtefactBase
