from __future__ import annotations

from dataclasses import replace
from typing import Any, Iterable, Type

from stackemic.plugins.sdk import PluginScope
from stackemic.runtime.boot.app.factory_resolution import validate_no_factories_in_stacks
from stackemic.runtime.boot.app.registration import register_runtime_stacks
from stackemic.runtime.boot.bootstrap.state import RuntimeState
from stackemic.runtime.plugins.selection import resolve_plugin_selection
from stackemic.runtime.serve.live.hotswaps import wire_hotswap_registry


def inherited_disabled_plugins(instance: Any) -> dict[str, Any]:
    """Return the application-level disabled plugins keyed by plugin name."""
    return {
        str(getattr(plugin, "name", "") or "").strip(): plugin
        for plugin in tuple(getattr(instance, "disabled_plugins", ()) or ())
        if str(getattr(plugin, "name", "") or "").strip()
    }


def stack_plugin_states(
    instance: Any,
    stack: type,
    inherited_disabled: dict[str, Any],
) -> tuple[tuple[Any, ...], tuple[Any, ...], tuple[Any, ...]]:
    """Return (states, scoped_runtime_entries, usages) for one stack scope."""
    scope_id = str(getattr(stack, "_stack_scope_id", "") or "")
    scope = PluginScope(
        kind="stack",
        id=scope_id,
        name=str(getattr(stack, "__name__", scope_id)),
        stack_name=str(getattr(stack, "__name__", scope_id)),
    )
    local_disabled = {
        str(getattr(plugin, "name", "") or "").strip(): plugin
        for plugin in tuple(getattr(stack, "get_disabled_plugins", lambda: ())() or ())
        if str(getattr(plugin, "name", "") or "").strip()
    }
    disabled_for_scope = {**inherited_disabled, **local_disabled}
    stack_explicit_names = {
        str(getattr(plugin, "name", "") or "").strip()
        for plugin in tuple(getattr(stack, "get_plugins", lambda: ())() or ())
    }
    selection = resolve_plugin_selection(
        explicit=tuple(getattr(stack, "get_plugins", lambda: ())() or ()),
        disabled=tuple(disabled_for_scope.values()),
        providers=(),
        scope=scope,
    )
    states: list[Any] = []
    for stack_state in selection.states:
        if (
            stack_state.status == "disabled"
            and stack_state.identity in inherited_disabled
            and stack_state.identity not in local_disabled
        ):
            stack_state = replace(
                stack_state,
                reason=(
                    "inherited app disable wins over explicit customization"
                    if stack_state.identity in stack_explicit_names
                    else "inherited app disable"
                ),
            )
        states.append(stack_state)
    # A stack inherits the plugins of its owning application, as the runtime
    # resolves them, unless the stack selects or disables the plugin itself.
    application_name = str(
        dict(getattr(instance, "_stack_application_ids", {}) or {}).get(scope_id, "") or ""
    )
    application_scope_id = f"application:{application_name}" if application_name else "app"
    selected_stack_names = {
        state.identity for state in selection.states if state.scope.id == scope_id
    }
    for application_state in tuple(getattr(instance, "plugin_states", ()) or ()):
        if (
            application_state.scope.kind != "app"
            or application_state.scope.id != application_scope_id
            or application_state.identity in selected_stack_names
        ):
            continue
        states.append(
            replace(
                application_state,
                scope=scope,
                reason=application_state.reason or "inherited application plugin",
            )
        )
    return tuple(states), tuple(selection.entries), tuple(selection.usages)


def init_stacks(
    state: RuntimeState,
    instance: Any,
    *,
    stacks: Iterable[Type],
    factory_manifest: Iterable[dict[str, Any]],
    artefact_catalog: Any,
    allow_empty: bool = False,
) -> RuntimeState:
    instance._stacks = []
    stacks_list = list(stacks or ())
    validate_no_factories_in_stacks(stacks_list)
    manifest = list(factory_manifest)
    instance._factory_manifest = manifest
    instance._artefact_catalog = artefact_catalog
    state.factory_manifest = manifest
    state.artefact_catalog = artefact_catalog

    if any(entry.get("hotswap") for entry in manifest):
        wire_hotswap_registry(instance)
    else:
        instance._hotswap_registry = None

    _, _ = register_runtime_stacks(
        instance,
        stacks_list,
        allow_empty=allow_empty,
    )
    scoped_runtime_plugins: list[tuple[PluginScope, Any, str]] = []
    inherited_disabled = inherited_disabled_plugins(instance)
    stack_states = list(getattr(instance, "plugin_states", ()) or ())
    for stack in getattr(instance, "_stacks", ()):
        states, entries, usages = stack_plugin_states(instance, stack, inherited_disabled)
        scoped_runtime_plugins.extend(entries)
        stack_states.extend(states)
        instance._plugin_selection_usages = (
            tuple(getattr(instance, "_plugin_selection_usages", ()) or ()) + usages
        )
    instance.plugin_states = tuple(stack_states)
    state.plugin_states = instance.plugin_states
    state.scoped_runtime_plugins = scoped_runtime_plugins
    return state


__all__ = ["init_stacks", "inherited_disabled_plugins", "stack_plugin_states"]
