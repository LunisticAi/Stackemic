from __future__ import annotations

from dataclasses import dataclass
from functools import wraps
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Mapping, Tuple, Type, TypeVar

from stackemic.core.stacks.orbit import Orbit

from .context import (
    DataProxy,
    LoopFrame,
    TemplateCapture,
    active_loop_frames,
    begin_template_capture,
    end_template_capture,
)

if TYPE_CHECKING:
    from .expand import FactoryData, FactoryExpansion

T = TypeVar("T")


@dataclass(frozen=True)
class StackTemplate:
    name: str
    cls: Type[Any]
    loops: Tuple[LoopFrame, ...]


@dataclass(frozen=True)
class OrbitTemplate:
    name: str
    cls: Type[Orbit]
    loops: Tuple[LoopFrame, ...]


class FactoryNamespace(dict):
    def __init__(self) -> None:
        super().__init__()
        self.templates: List[StackTemplate] = []
        self.orbit_templates: List[OrbitTemplate] = []
        super().__setitem__("data", DataProxy())

    def __setitem__(self, key: str, value: Any) -> None:
        if isinstance(value, type) and issubclass(value, Orbit) and value is not Orbit:
            self.orbit_templates.append(
                OrbitTemplate(name=key, cls=value, loops=active_loop_frames())
            )
        elif isinstance(value, type) and getattr(value, "_factory_models", None) is not None:
            self.templates.append(StackTemplate(name=key, cls=value, loops=active_loop_frames()))
        super().__setitem__(key, value)


class FactoryMeta(type):
    @classmethod
    def __prepare__(
        metacls,
        name: str,
        bases: Tuple[type, ...],
        /,
        **kwargs: Any,
    ) -> FactoryNamespace:
        begin_template_capture()
        return FactoryNamespace()

    def __new__(
        metacls,
        name: str,
        bases: Tuple[type, ...],
        namespace: Mapping[str, Any],
        **kwargs: Any,
    ) -> type:
        hotswap = kwargs.pop("hotswap", None)
        refreshable = kwargs.pop("refreshable", None)
        templates = tuple(getattr(namespace, "templates", ()))
        orbit_templates = tuple(getattr(namespace, "orbit_templates", ()))
        cleaned: Dict[str, Any] = dict(namespace)
        cleaned.pop("data", None)
        try:
            cls = super().__new__(metacls, name, bases, cleaned, **kwargs)
            if hotswap is not None:
                setattr(cls, "hotswap", bool(hotswap))
            if refreshable is not None:
                setattr(cls, "refreshable", bool(refreshable))
            setattr(cls, "__stackemic_factory_templates__", templates)
            setattr(cls, "__stackemic_orbit_templates__", orbit_templates)
            return cls
        finally:
            end_template_capture()


class Factory(metaclass=FactoryMeta):
    tag: str | None = None
    hotswap: bool = False
    refreshable: bool = False

    def load(self, ctx: Mapping[str, Any] | None = None) -> Any:
        return None

    @classmethod
    def __stackemic_expansion__(
        cls,
        ctx: Mapping[str, Any] | None = None,
        supplied: "FactoryData | None" = None,
    ) -> "FactoryExpansion":
        from .expand import expand_factory

        return expand_factory(cls, ctx=ctx, supplied=supplied)


def capture_factory_template_body(fn: Callable[..., T]) -> Callable[..., T]:
    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> T:
        with TemplateCapture():
            return fn(*args, **kwargs)

    return wrapper
