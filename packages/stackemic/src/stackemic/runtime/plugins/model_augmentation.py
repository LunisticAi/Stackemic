"""App plugin model augmentation resolution, deduplication, and application.

Extracted from Stackemic private methods into standalone functions
that accept the Stackemic instance as their first parameter.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple, Type

from ...core.models.orm import relationship_declarations
from ...plugins.sdk import (
    ModelAugmentation,
    Plugin,
    PluginContext,
    PluginContribution,
    PluginScope,
    is_plugin_instance,
    plugin_configuration_fingerprint,
    record_plugin_usage,
)

GLOBAL_MODEL_PLUGINS: object = object()
"""Sentinel key used to store global (app-scope) model augmentations."""

_MODEL_PLUGIN_SELECTION = "__stackemic_model_plugin_selection__"


def resolve_plugin_state(
    instance: Any,
    *,
    plugins: Optional[Iterable[Any]],
) -> Tuple[List[Plugin], Dict[object, Tuple[ModelAugmentation, ...]]]:
    """Resolve raw plugin instances into runtime plugins and model augmentations.

    Returns (runtime_plugins, model_augmentations_by_key), where the
    second element maps GLOBAL_MODEL_PLUGINS to a deduplicated tuple
    of ModelAugmentation instances contributed by app-scope plugins.
    """
    runtime_plugins: List[Plugin] = []
    global_model_augmentations: List[ModelAugmentation] = []

    for entry in plugins or ():
        source = "explicit"
        if (
            isinstance(entry, tuple)
            and len(entry) in (2, 3)
            and isinstance(entry[0], PluginScope)
            and is_plugin_instance(entry[1])
        ):
            source = str(entry[2] or "explicit") if len(entry) == 3 else "explicit"
            runtime_plugins.append(entry)  # type: ignore[arg-type]
            if source != "explicit" or entry[0].kind != "app" or entry[0].id != "app":
                continue
            plugin = entry[1]
            contribution = _build_model_contribution(instance, plugin, entry[0])
            global_model_augmentations.extend(tuple(contribution.model_augmentations))
            continue
        if is_plugin_instance(entry):
            runtime_plugins.append(entry)
            contribution = _build_model_contribution(
                instance,
                entry,
                PluginScope(kind="app", id="app", name="app"),
            )
            global_model_augmentations.extend(tuple(contribution.model_augmentations))
            continue
        raise TypeError("plugins[n] must be a Plugin instance implementing build(ctx).")

    resolved_model_plugins = resolve_model_plugins(
        global_plugins=global_model_augmentations,
    )
    return runtime_plugins, resolved_model_plugins


def _build_model_contribution(
    instance: Any,
    plugin: Plugin,
    scope: PluginScope,
) -> PluginContribution:
    cache = getattr(instance, "_plugin_model_contributions", None)
    key = (scope.id, id(plugin))
    if isinstance(cache, dict) and key in cache:
        cached: PluginContribution = cache[key]
        return cached
    context = _build_model_phase_context(instance)
    if scope != context.scope:
        context = PluginContext(
            app=instance,
            scope=scope,
            phase="model",
            database_backend=context.database_backend,
            base_model=context.base_model,
            project_key=context.project_key,
            adapter_names=context.adapter_names,
            primary_adapter_name=context.primary_adapter_name,
        )
    contribution = plugin.build(context)
    if not isinstance(contribution, PluginContribution):
        raise TypeError(
            f"Plugin '{plugin.name}' returned PluginContribution, "
            f"got {type(contribution).__name__}."
        )
    if isinstance(cache, dict):
        cache[key] = contribution
    return contribution


def resolve_model_plugins(
    *,
    global_plugins: Optional[Iterable[ModelAugmentation]] = None,
) -> Dict[object, Tuple[ModelAugmentation, ...]]:
    """Deduplicate and group model augmentations by key.

    Currently only the ``GLOBAL_MODEL_PLUGINS`` key is used.
    """
    resolved: Dict[object, Tuple[ModelAugmentation, ...]] = {}

    resolved_global_plugins = list(global_plugins or ())
    if resolved_global_plugins:
        deduped_global_plugins: List[ModelAugmentation] = []
        seen_plugins: set[str] = set()
        for plugin in resolved_global_plugins:
            if not isinstance(plugin, ModelAugmentation):
                continue
            key = str(plugin.name or "")
            if key in seen_plugins:
                continue
            seen_plugins.add(key)
            deduped_global_plugins.append(plugin)
        resolved[GLOBAL_MODEL_PLUGINS] = tuple(deduped_global_plugins)

    return resolved


def apply_model_plugins(
    instance: Any,
    model: Type,
    *,
    extra_plugins: Iterable[ModelAugmentation] = (),
    excluded_names: Iterable[str] = (),
) -> None:
    """Apply global and extra model augmentations to *model*.

    Merges augmentations from ``instance._model_plugins[GLOBAL_MODEL_PLUGINS]``
    with *extra_plugins*, deduplicating by name, then calls
    ``model.apply_model_augmentations`` and re-extracts fields and methods.
    """
    excluded = {str(name or "").strip() for name in excluded_names if str(name or "").strip()}
    global_augmentations = tuple(
        augmentation
        for augmentation in instance._model_plugins.get(GLOBAL_MODEL_PLUGINS, ())
        if str(getattr(augmentation, "name", "") or "").strip() not in excluded
    )
    merged_augmentations: List[ModelAugmentation] = []
    seen_names: set[str] = set()

    for augmentation in (*tuple(extra_plugins), *global_augmentations):
        if not isinstance(augmentation, ModelAugmentation):
            continue
        key = str(augmentation.name or "").strip()
        if key in seen_names:
            continue
        seen_names.add(key)
        merged_augmentations.append(augmentation)

    requested_selection = tuple(
        _augmentation_selection(augmentation) for augmentation in merged_augmentations
    )
    previous_selection = model.__dict__.get(_MODEL_PLUGIN_SELECTION)
    if previous_selection is not None:
        previous_tuple = tuple(_normalize_selection(item) for item in previous_selection)
        if previous_tuple != requested_selection:
            _record_shared_model_usage(
                instance,
                model,
                previous_selection=previous_tuple,
                requested_selection=requested_selection,
            )
        # SQLAlchemy maps model classes globally. Preserve existing mapped fields and
        # plugin callables when another application reuses this class with a different
        # selection; model-specific isolation requires a separate model class.
        return

    setattr(model, _MODEL_PLUGIN_SELECTION, requested_selection)

    current_relationships = relationship_declarations(model)
    stored_relationships = model.__dict__.get("__relationships__", {})
    if not merged_augmentations and current_relationships == stored_relationships:
        return

    if merged_augmentations:
        model.apply_model_augmentations(tuple(merged_augmentations))
    refresh = getattr(model, "_refresh_model_metadata", None)
    if callable(refresh):
        refresh()
        return
    model._extract_fields()
    model._extract_raw_fields()
    model._ensure_orm_mapping(force=True)
    model._process_methods()


def _record_shared_model_usage(
    instance: Any,
    model: Type,
    *,
    previous_selection: Tuple[Tuple[str, str, str], ...],
    requested_selection: Tuple[Tuple[str, str, str], ...],
) -> None:
    affected_names = tuple(
        dict.fromkeys(
            name for name, _provenance, _fingerprint in (*previous_selection, *requested_selection)
        )
    )
    source_location = (
        f"{getattr(model, '__module__', '<unknown>')}:"
        f"{getattr(model, '__qualname__', getattr(model, '__name__', '<unknown>'))}"
    )
    for name in affected_names:
        record_plugin_usage(
            instance,
            plugin=name,
            kind="shared-model-augmentation",
            source_location=source_location,
            owner=getattr(model, "__name__", None),
            details={
                "mapped_selection": [
                    {"name": name, "provenance": provenance, "fingerprint": fingerprint}
                    for name, provenance, fingerprint in previous_selection
                ],
                "requested_selection": [
                    {"name": name, "provenance": provenance, "fingerprint": fingerprint}
                    for name, provenance, fingerprint in requested_selection
                ],
                "behavior": "existing mapped fields and plugin callables remain shared",
            },
        )


def _augmentation_selection(
    augmentation: ModelAugmentation,
) -> Tuple[str, str, str]:
    name = str(augmentation.name or "").strip()
    apply = augmentation.apply
    provenance = str(getattr(augmentation, "provenance", "") or "").strip()
    fingerprint = str(getattr(augmentation, "configuration_fingerprint", "") or "").strip()
    owner = getattr(apply, "__self__", None)
    if owner is None:
        closure = getattr(apply, "__closure__", ()) or ()
        for cell in closure:
            try:
                candidate = cell.cell_contents
            except ValueError:
                continue
            if callable(getattr(candidate, "build", None)) and getattr(candidate, "name", None):
                owner = candidate
                break
    if owner is not None:
        if not provenance:
            provenance = f"{type(owner).__module__}:{type(owner).__qualname__}"
        if not fingerprint:
            fingerprint = plugin_configuration_fingerprint(owner)
    if not provenance:
        provenance = (
            f"{getattr(apply, '__module__', type(apply).__module__)}:"
            f"{getattr(apply, '__qualname__', type(apply).__qualname__)}"
        )
    if not fingerprint:
        fingerprint = provenance
    return name, provenance, fingerprint


def _normalize_selection(value: Any) -> Tuple[str, str, str]:
    if isinstance(value, (list, tuple)) and len(value) == 3:
        return tuple(str(item or "") for item in value)  # type: ignore[return-value]
    name = str(value or "")
    return name, name, name


def build_stack_model_augmentations(
    instance: Any,
    stack_cls: Type,
) -> Tuple[ModelAugmentation, ...]:
    """Discover and build model augmentations from stack-scoped plugins.

    Iterates ``stack_cls.get_plugins()``, calls ``plugin.build(ctx)``
    with a stack-scoped PluginContext, and collects ``model_augmentations``
    from each contribution.
    """
    scope_id = str(getattr(stack_cls, "_stack_scope_id", "") or "")
    if not scope_id:
        return ()

    scope = PluginScope(
        kind="stack",
        id=scope_id,
        name=stack_cls.__name__,
        stack_name=stack_cls.__name__,
    )
    augmentations: List[ModelAugmentation] = []
    disabled_names = {
        str(getattr(plugin, "name", "") or "").strip()
        for plugin in tuple(getattr(stack_cls, "get_disabled_plugins", lambda: ())() or ())
    }
    disabled_names.update(
        str(getattr(plugin, "name", "") or "").strip()
        for plugin in tuple(getattr(instance, "disabled_plugins", ()) or ())
    )
    for plugin in tuple(getattr(stack_cls, "get_plugins", lambda: ())() or ()):
        if not is_plugin_instance(plugin):
            raise TypeError(
                f"Stack plugin for scope '{scope.name}' must be a "
                "Plugin instance implementing build(ctx)."
            )
        if str(getattr(plugin, "name", "") or "").strip() in disabled_names:
            continue
        contribution = _build_model_contribution(instance, plugin, scope)
        augmentations.extend(tuple(contribution.model_augmentations))
    return tuple(augmentations)


def _build_model_phase_context(instance: Any) -> PluginContext:
    """Build a model-phase PluginContext for the app scope."""
    return PluginContext(
        app=instance,
        scope=PluginScope(kind="app", id="app", name="app"),
        phase="model",
        database_backend=getattr(
            getattr(instance, "database_runtime", None),
            "backend_name",
            "unknown",
        ),
        base_model=instance.base_model,
        project_key=getattr(instance, "project_key", None),
        adapter_names=tuple(adapter.name for adapter in getattr(instance, "adapters", {}).values()),
        primary_adapter_name=getattr(
            getattr(
                instance,
                "adapters",
                {},
            ).get(
                getattr(instance, "primary_adapter_name", ""),
                None,
            ),
            "name",
            "",
        ),
    )


__all__ = [
    "GLOBAL_MODEL_PLUGINS",
    "apply_model_plugins",
    "build_stack_model_augmentations",
    "resolve_model_plugins",
    "resolve_plugin_state",
]
