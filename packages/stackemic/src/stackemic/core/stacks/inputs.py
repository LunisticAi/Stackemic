"""Typed normalization for Stack(...) input ingestion."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Iterable, Literal, Type

from ..contracts.class_arguments import object_from_class
from ..models.base import BaseModel

StackInputKind = Literal["primary", "model", "constellation", "plugin"]


@dataclass(frozen=True)
class StackInput:
    kind: StackInputKind
    value: Any
    source: str
    index: int


@dataclass(frozen=True)
class NormalizedStackInputs:
    primary: Type
    models: tuple[Type, ...] = ()
    constellations: tuple[Type, ...] = ()
    plugins: tuple[Any, ...] = ()
    disabled_plugins: tuple[Any, ...] = ()
    ordered_items: tuple[StackInput, ...] = ()
    scope_id: str = ""


def is_constellation(cls: Type) -> bool:
    return getattr(cls, "__is_constellation__", False) and cls.__name__ != "Constellation"


def _is_model_class(entry: Any) -> bool:
    return isinstance(entry, type) and issubclass(entry, BaseModel)


def _is_stack_model_class(entry: Any) -> bool:
    return (
        isinstance(entry, type)
        and hasattr(entry, "get_config")
        and callable(getattr(entry, "get_config", None))
        and hasattr(entry, "_factory_models")
    )


def _is_plugin_instance(entry: Any) -> bool:
    return (
        not isinstance(entry, type)
        and isinstance(getattr(entry, "name", None), str)
        and callable(getattr(entry, "build", None))
    )


def _scope_id_from_items(primary: Type, ordered: list[StackInput]) -> str:
    parts = [f"{primary.__module__}.{primary.__qualname__}"]
    parts.extend(
        f"{item.kind}:{getattr(item.value, '__module__', item.value.__class__.__module__)}."
        f"{getattr(item.value, '__qualname__', item.value.__class__.__qualname__)}"
        for item in ordered
    )
    digest = hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:12]
    return f"stack_{digest}"


def normalize_stack_inputs(
    primary: Type,
    *items: Any,
    parents: Iterable[Type] = (),
    constellations: Iterable[Type] = (),
    plugins: Iterable[Any] = (),
    disabled_plugins: Iterable[Any] = (),
) -> NormalizedStackInputs:
    if (not _is_model_class(primary) and not _is_stack_model_class(primary)) or is_constellation(
        primary
    ):
        raise TypeError(f"Stack primary must be a BaseModel subclass; got {primary!r}")

    ordered_items: list[StackInput] = [
        StackInput(kind="primary", value=primary, source="primary", index=0)
    ]
    models: list[Type] = []
    constellation_entries: list[Type] = []
    resolved_plugins: list[Any] = []
    resolved_disabled_plugins: list[Any] = []

    def _append_plugin_from_entry(entry: Any, source: str, index: int) -> bool:
        entry = object_from_class(entry, option="plugins")
        if _is_plugin_instance(entry):
            resolved_plugins.append(entry)
            ordered_items.append(StackInput(kind="plugin", value=entry, source=source, index=index))
            return True
        return False

    for idx, entry in enumerate(items):
        if is_constellation(entry):
            constellation_entries.append(entry)
            ordered_items.append(
                StackInput(kind="constellation", value=entry, source="items", index=idx)
            )
            continue
        if _is_model_class(entry):
            models.append(entry)
            ordered_items.append(StackInput(kind="model", value=entry, source="items", index=idx))
            continue
        if _is_stack_model_class(entry):
            models.append(entry)
            ordered_items.append(StackInput(kind="model", value=entry, source="items", index=idx))
            continue
        if _append_plugin_from_entry(entry, "items", idx):
            continue
        raise TypeError(f"plugins[{idx}] must be a Plugin instance implementing build(ctx).")

    for idx, entry in enumerate(parents):
        if not (
            (_is_model_class(entry) or _is_stack_model_class(entry)) and not is_constellation(entry)
        ):
            raise TypeError(f"parents[{idx}] must be a model class; got {entry!r}")
        models.append(entry)
        ordered_items.append(StackInput(kind="model", value=entry, source="parents", index=idx))

    for idx, entry in enumerate(constellations):
        if not (isinstance(entry, type) and is_constellation(entry)):
            raise TypeError(
                f"constellations[{idx}] must be a Constellation subclass; got {entry!r}"
            )
        constellation_entries.append(entry)
        ordered_items.append(
            StackInput(kind="constellation", value=entry, source="constellations", index=idx)
        )

    for idx, entry in enumerate(plugins):
        if _append_plugin_from_entry(entry, "plugins", idx):
            continue
        raise TypeError(f"plugins[{idx}] must be a Plugin instance implementing build(ctx).")

    for idx, entry in enumerate(disabled_plugins):
        entry = object_from_class(entry, option="disabled_plugins")
        if _is_plugin_instance(entry):
            resolved_disabled_plugins.append(entry)
            continue
        raise TypeError(
            f"disabled_plugins[{idx}] must be a Plugin instance implementing build(ctx)."
        )

    plugin_names = [str(getattr(plugin, "name", "")).strip() for plugin in resolved_plugins]
    disabled_names = [
        str(getattr(plugin, "name", "")).strip() for plugin in resolved_disabled_plugins
    ]
    if len(set(plugin_names)) != len(plugin_names):
        raise ValueError("Duplicate explicit plugin name in Stack(..., plugins=...).")
    if len(set(disabled_names)) != len(disabled_names):
        raise ValueError("Duplicate disabled plugin name in Stack(..., disabled_plugins=...).")
    return NormalizedStackInputs(
        primary=primary,
        models=tuple(models),
        constellations=tuple(constellation_entries),
        plugins=tuple(resolved_plugins),
        disabled_plugins=tuple(resolved_disabled_plugins),
        ordered_items=tuple(ordered_items),
        scope_id=_scope_id_from_items(primary, ordered_items),
    )
