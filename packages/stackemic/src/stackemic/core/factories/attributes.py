"""Copy what the author wrote on a Factory template class to a generated class."""

from __future__ import annotations

import copy
import functools
import re
import types
from dataclasses import fields as dataclass_fields
from dataclasses import is_dataclass
from typing import Any, Callable, Iterable, Mapping, Sequence

from sqlalchemy import text
from sqlalchemy.schema import CheckConstraint, Constraint
from sqlalchemy.sql.elements import TextClause

from ..models.decorators import EndpointMethod, endpoint_original
from .context import DataProxy, LoopFrame, TemplateSymbol


class FactoryExpansionError(ValueError):
    pass


_TOKEN_RE = re.compile(r"\{([^{}]+)\}")
_LOOPS_ATTRIBUTE = "_stackemic_factory_loops"

# Python and the framework set these names on every template class. A generated class
# gets its own values when it is created.
_CLASS_STATE = frozenset(
    {
        "__annotate__",
        "__annotate_func__",
        "__annotations__",
        "__annotations_cache__",
        "__applied_model_plugins__",
        "__conditional_annotations__",
        "__dict__",
        "__embedding_name__",
        "__fields__",
        "__firstlineno__",
        "__http_methods__",
        "__job_methods__",
        "__method_references__",
        "__model_namespaces__",
        "__module__",
        "__network_methods__",
        "__private_methods__",
        "__qualname__",
        "__raw_fields__",
        "__relationships__",
        "__static_attributes__",
        "__vector_fields__",
        "__vector_role_fields__",
        "__weakref__",
        "_latest_subclass",
        "_stack_scope_id",
        "_subclass_job_methods",
        "_subclass_methods",
        "_subclass_network_methods",
        "_subclass_private_methods",
        "_surface_classes",
    }
)
# ``__name__`` names the generated class, so expansion reads it before this copy.
_CONSUMED = frozenset({"__name__"})
_UNSUPPORTED = {
    "__slots__": "the generated class needs its own instance dictionary",
    "__table__": "each generated class owns its table; declare __tablename__ and fields",
    "__mapper__": "each generated class owns its mapper; declare __tablename__ and fields",
}


def get_attr(value: Any, name: str) -> Any:
    if isinstance(value, Mapping):
        return value[name]
    return getattr(value, name)


def resolve_path(data: Any, env: Mapping[str, Any], path: Sequence[str]) -> Any:
    if not path:
        return None
    head, *tail = path
    if head == "data":
        value = data
    elif head in env:
        value = env[head]
    else:
        raise FactoryExpansionError(f"Unknown factory template variable '{head}'.")
    for part in tail:
        value = get_attr(value, part)
    return value


def render(value: Any, *, data: Any, env: Mapping[str, Any]) -> Any:
    """Replace every captured template value in ``value``; keep other objects as authored."""
    if isinstance(value, TemplateSymbol):
        return resolve_path(data, env, value.path)
    if isinstance(value, DataProxy):
        return data
    if type(value) is str:
        return _render_text(value, data=data, env=env)
    if type(value) in (tuple, list, set, frozenset):
        return type(value)(render(item, data=data, env=env) for item in value)
    if type(value) is dict:
        return {
            render(key, data=data, env=env): render(item, data=data, env=env)
            for key, item in value.items()
        }
    if isinstance(value, Constraint):
        return _render_constraint(value, data=data, env=env)
    if is_dataclass(value) and not isinstance(value, type) and _is_frozen(value):
        return _render_dataclass(value, data=data, env=env)
    return value


def _render_text(value: str, *, data: Any, env: Mapping[str, Any]) -> str:
    def _replace(match: re.Match[str]) -> str:
        parts = tuple(part for part in match.group(1).split(".") if part)
        if not parts or parts == ("data",) or (parts[0] != "data" and parts[0] not in env):
            return match.group(0)
        return str(resolve_path(data, env, parts))

    return _TOKEN_RE.sub(_replace, value)


def _render_constraint(value: Constraint, *, data: Any, env: Mapping[str, Any]) -> Constraint:
    # SQLAlchemy attaches a constraint to one table, so each generated class needs a copy.
    rendered = copy.deepcopy(value)
    if isinstance(rendered.name, str):
        rendered.name = _render_text(str(rendered.name), data=data, env=env)
    if isinstance(rendered, CheckConstraint) and isinstance(rendered.sqltext, TextClause):
        rendered.sqltext = text(_render_text(rendered.sqltext.text, data=data, env=env))
    return rendered


def _is_frozen(value: Any) -> bool:
    return bool(getattr(getattr(value, "__dataclass_params__", None), "frozen", False))


def _render_dataclass(value: Any, *, data: Any, env: Mapping[str, Any]) -> Any:
    changed: dict[str, Any] = {}
    for item in dataclass_fields(value):
        current = getattr(value, item.name, None)
        rendered = render(current, data=data, env=env)
        if rendered is not current and rendered != current:
            changed[item.name] = rendered
    if not changed:
        return value
    clone = copy.copy(value)
    for name, rendered in changed.items():
        object.__setattr__(clone, name, rendered)
    return clone


def _render_symbols(value: Any, *, data: Any, env: Mapping[str, Any]) -> Any:
    """Replace captured template symbols and keep every other object as authored."""
    if isinstance(value, TemplateSymbol):
        return resolve_path(data, env, value.path)
    if type(value) in (tuple, list):
        items = [_render_symbols(item, data=data, env=env) for item in value]
        if all(rendered is item for rendered, item in zip(items, value)):
            return value
        return type(value)(items)
    if type(value) is dict:
        rendered_items = {
            key: _render_symbols(item, data=data, env=env) for key, item in value.items()
        }
        if all(rendered_items[key] is item for key, item in value.items()):
            return value
        return rendered_items
    return value


def expand_frames(
    frames: Sequence[LoopFrame],
    *,
    data: Any,
    env: Mapping[str, Any] | None = None,
) -> Iterable[dict[str, Any]]:
    base_env = dict(env or {})
    if not frames:
        yield base_env
        return
    first, *rest = frames
    if first.alias in base_env:
        yield from expand_frames(rest, data=data, env=base_env)
        return
    collection = resolve_path(data, base_env, first.path)
    for item in collection:
        next_env = dict(base_env)
        next_env[first.alias] = item
        yield from expand_frames(rest, data=data, env=next_env)


def slug(value: Any) -> str:
    for attr in ("slug", "safe_id", "plugin_id", "name", "id"):
        try:
            result = get_attr(value, attr)
        except Exception:
            continue
        if result is not None:
            return re.sub(r"[^0-9a-zA-Z_]+", "_", str(result)).strip("_").lower()
    return re.sub(r"[^0-9a-zA-Z_]+", "_", str(value)).strip("_").lower()


def _method_name(base_name: str, extra_env: Mapping[str, Any]) -> str:
    if not extra_env:
        return base_name
    if len(extra_env) == 1:
        alias, value = next(iter(extra_env.items()))
        suffix = slug(value)
        marker = f"_{alias}"
        if base_name.endswith(marker):
            return f"{base_name[: -len(alias)]}{suffix}"
        return f"{base_name}_{suffix}"
    return "_".join([base_name, *(slug(value) for value in extra_env.values())])


class TemplateAttributes:
    """The authored attributes of one template class, ready for one generated class."""

    def __init__(
        self,
        template_cls: type[Any],
        *,
        class_name: str,
        loops: Sequence[LoopFrame],
        data: Any,
        env: Mapping[str, Any],
    ) -> None:
        self._template_cls = template_cls
        self._class_name = class_name
        self._loops = tuple(loops)
        self._data = data
        self._env = env
        # Zero-argument super() reads the class from this cell.
        self._class_cell = types.CellType()

    def bind_class(self, generated_cls: type[Any]) -> None:
        self._class_cell.cell_contents = generated_cls

    def collect(self) -> dict[str, Any]:
        attributes: dict[str, Any] = {}
        inner_aliases = self._inner_loop_aliases()
        for name, value in vars(self._template_cls).items():
            if name in _UNSUPPORTED:
                raise FactoryExpansionError(
                    f"Factory template '{self._template_cls.__name__}' declares '{name}', which "
                    f"a generated class cannot keep: {_UNSUPPORTED[name]}."
                )
            if (
                name in _CLASS_STATE
                or name in _CONSUMED
                or name in inner_aliases
                or name.startswith("__stackemic_")
                or (name == "__doc__" and value is None)
            ):
                continue
            for generated_name, generated in self._generate(name, value, inner_aliases):
                if generated_name in attributes:
                    kind = "method" if _is_method(value) else "attribute"
                    raise FactoryExpansionError(
                        f"Factory generated duplicate {kind} '{generated_name}' on "
                        f"{self._class_name}."
                    )
                attributes[generated_name] = generated
        return attributes

    def _inner_loop_aliases(self) -> frozenset[str]:
        """Loop variables of ``for`` loops inside the class body; Python leaves them there."""
        return frozenset(
            name
            for name, value in vars(self._template_cls).items()
            if isinstance(value, TemplateSymbol) and value.path == (name,) and name not in self._env
        )

    def _generate(
        self, name: str, value: Any, inner_aliases: frozenset[str]
    ) -> Iterable[tuple[str, Any]]:
        if not _is_method(value):
            yield name, self._render_value(name, value, inner_aliases)
            return
        function = endpoint_original(value)
        frames = tuple(getattr(function, _LOOPS_ATTRIBUTE, ()) or ())
        outer = {(frame.alias, frame.path) for frame in self._loops}
        extra = tuple(frame for frame in frames if (frame.alias, frame.path) not in outer)
        if not extra:
            self._require_bound_loops(name, function, inner_aliases)
        for method_env in expand_frames(extra, data=self._data, env=self._env):
            extra_env = {key: item for key, item in method_env.items() if key not in self._env}
            generated_name = _method_name(name, extra_env)
            yield generated_name, self._clone_method(generated_name, value, method_env)

    def _require_bound_loops(self, name: str, function: Any, inner_aliases: frozenset[str]) -> None:
        code = getattr(function, "__code__", None)
        used = sorted(inner_aliases.intersection(getattr(code, "co_names", ())))
        if used:
            raise FactoryExpansionError(
                f"Factory template '{self._template_cls.__name__}' cannot copy '{name}': it reads "
                f"the loop variable '{used[0]}', and only a decorated method repeats for each "
                "item of a loop inside the class."
            )

    def _render_value(self, name: str, value: Any, inner_aliases: frozenset[str]) -> Any:
        if isinstance(value, (staticmethod, classmethod)):
            self._require_bound_loops(name, value.__func__, inner_aliases)
            return type(value)(self._clone_function(value.__func__, name=name, env=self._env))
        if type(value) is property:
            getter, setter, deleter = (
                None if part is None else self._clone_function(part, name=name, env=self._env)
                for part in (value.fget, value.fset, value.fdel)
            )
            return property(getter, setter, deleter, doc=value.__doc__)
        if type(value) is functools.cached_property:
            return functools.cached_property(
                self._clone_function(value.func, name=name, env=self._env)
            )
        try:
            return render(value, data=self._data, env=self._env)
        except (LookupError, AttributeError, TypeError, ValueError) as exc:
            if name == "__doc__":
                return value
            raise FactoryExpansionError(
                f"Factory template '{self._template_cls.__name__}' cannot render '{name}': {exc}"
            ) from exc

    def _clone_method(self, name: str, value: Any, env: Mapping[str, Any]) -> Any:
        cloned = self._clone_function(endpoint_original(value), name=name, env=env)
        # Undecorated functions stay plain; the class hooks classify them as for any class.
        return type(value)(cloned) if isinstance(value, EndpointMethod) else cloned

    def _clone_function(self, fn: Callable[..., Any], *, name: str, env: Mapping[str, Any]) -> Any:
        if not isinstance(fn, types.FunctionType):
            return fn
        data = self._data
        globals_copy = dict(fn.__globals__)
        globals_copy.update(env)
        cloned = types.FunctionType(
            fn.__code__,
            globals_copy,
            name,
            _render_symbols(fn.__defaults__, data=data, env=env),
            self._closure(fn),
        )
        cloned.__kwdefaults__ = _render_symbols(
            getattr(fn, "__kwdefaults__", None), data=data, env=env
        )
        # EndpointMethod reads __annotations__ at decoration time, while the loop alias
        # still binds a TemplateSymbol, so lazy annotations (PEP 649) are already
        # evaluated here. String annotations stay as source and resolve against the
        # cloned globals.
        cloned.__annotations__ = {
            key: _render_symbols(annotation, data=data, env=env)
            for key, annotation in (getattr(fn, "__annotations__", {}) or {}).items()
        }
        cloned.__doc__ = fn.__doc__
        cloned.__module__ = fn.__module__
        cloned.__qualname__ = name
        for key, item in vars(fn).items():
            if key == _LOOPS_ATTRIBUTE:
                continue
            if key == "_http_metadata" or key.startswith("_stackemic_"):
                item = render(copy.deepcopy(item), data=data, env=env)
            setattr(cloned, key, item)
        return cloned

    def _closure(self, fn: types.FunctionType) -> tuple[types.CellType, ...] | None:
        if fn.__closure__ is None or "__class__" not in fn.__code__.co_freevars:
            return fn.__closure__
        return tuple(
            self._class_cell if variable == "__class__" else cell
            for variable, cell in zip(fn.__code__.co_freevars, fn.__closure__)
        )


def _is_method(value: Any) -> bool:
    return isinstance(value, (EndpointMethod, types.FunctionType)) or (
        callable(value)
        and not isinstance(value, type)
        and getattr(value, "_http_metadata", None) is not None
    )


__all__ = [
    "FactoryExpansionError",
    "TemplateAttributes",
    "expand_frames",
    "get_attr",
    "render",
    "slug",
]
