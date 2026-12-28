"""Bounded reconciliation of authored plugin usage and effective state."""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from typing import Any, Iterable

from stackemic.plugins.sdk import PluginState, PluginUsage

_logger = logging.getLogger("stackemic.plugins")


@dataclass(frozen=True)
class PluginUsageDiagnostic:
    code: str
    plugin: str
    scope: str
    status: str
    reason: str
    locations: tuple[str, ...]
    behavior: str
    remedy: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "plugin": self.plugin,
            "scope": self.scope,
            "status": self.status,
            "reason": self.reason,
            "locations": list(self.locations),
            "behavior": self.behavior,
            "remedy": self.remedy,
        }


def reconcile_plugin_usage(
    states: Iterable[PluginState],
    usages: Iterable[PluginUsage],
) -> tuple[PluginUsageDiagnostic, ...]:
    state_map: dict[tuple[str, str], PluginState] = {}
    for state in states:
        state_map[(state.identity, state.scope.id)] = state

    grouped: dict[tuple[str, str, str, str], tuple[set[str], set[str]]] = {}
    for usage in usages:
        resolved_state = _resolve_state(state_map, usage)
        if (
            usage.kind != "shared-model-augmentation"
            and resolved_state is not None
            and resolved_state.status in {"selected", "ready"}
        ):
            continue
        key = (
            usage.plugin,
            usage.scope,
            resolved_state.status if resolved_state is not None else "inactive",
            resolved_state.reason
            if resolved_state is not None
            else "provider is not installed in this scope",
        )
        locations, kinds = grouped.setdefault(key, (set(), set()))
        locations.add(usage.source_location)
        kinds.add(usage.kind)

    diagnostics: list[PluginUsageDiagnostic] = []
    for (plugin, scope, status, reason), (locations, kinds) in sorted(grouped.items()):
        if "shared-model-augmentation" in kinds:
            remedy = (
                f"Use a separate model class for {plugin} with a different schema, or use "
                "the same model plugin selection in every application that reuses this class."
            )
            behavior = (
                "SQLAlchemy model metadata is shared across applications; existing mapped fields "
                "and plugin callables remain available, while this application's differing plugin "
                "selection is not reapplied."
            )
        elif status == "disabled" and "customization" in reason:
            remedy = (
                f"Remove disabled_plugins=[...] for {plugin} to activate the plugin, "
                "or remove the declaration."
            )
            behavior = (
                f"{', '.join(sorted(kinds))} declaration(s) cannot provide its plugin capability; "
                "execution remains explicit rather than silently falling back."
            )
        else:
            remedy = f"Add the {plugin} plugin to plugins=[...], or remove the declaration."
            behavior = (
                f"{', '.join(sorted(kinds))} declaration(s) cannot provide its plugin capability; "
                "execution remains explicit rather than silently falling back."
            )
        diagnostics.append(
            PluginUsageDiagnostic(
                code=(
                    "STACKEMIC_PLUGIN_CONFIGURATION_REQUIRED"
                    if status == "configuration-required"
                    else "STACKEMIC_PLUGIN_INACTIVE"
                ),
                plugin=plugin,
                scope=scope,
                status=status,
                reason=reason,
                locations=tuple(sorted(locations)),
                behavior=behavior,
                remedy=remedy,
            )
        )
    return tuple(diagnostics)


def collect_plugin_usages(instance: Any) -> tuple[PluginUsage, ...]:
    found: list[PluginUsage] = []
    seen: set[tuple[str, str, str, str]] = set()
    for usage in tuple(getattr(instance, "_plugin_selection_usages", ()) or ()):
        if not isinstance(usage, PluginUsage):
            continue
        key = (usage.plugin, usage.kind, usage.scope, usage.source_location)
        if key not in seen:
            seen.add(key)
            found.append(usage)
    _collect_from_object(instance, found, seen)
    for stack in tuple(getattr(instance, "_stacks", ()) or ()):
        stack_scope_id = str(getattr(stack, "_stack_scope_id", "") or "")
        _collect_from_object(stack, found, seen, scope=stack_scope_id or None)
        for method in _iter_model_callables(stack):
            _collect_from_object(method, found, seen, scope=stack_scope_id or None)
        for model in tuple(getattr(stack, "get_models", lambda: ())() or ()):
            _collect_from_object(model, found, seen, scope=stack_scope_id or None)
            for method in _iter_model_callables(model):
                _collect_from_object(method, found, seen, scope=stack_scope_id or None)
        for plugin in tuple(getattr(stack, "get_plugins", lambda: ())() or ()):
            _collect_from_object(plugin, found, seen)
        for plugin in tuple(getattr(stack, "get_disabled_plugins", lambda: ())() or ()):
            _collect_from_object(plugin, found, seen)
    for plugin in tuple(getattr(instance, "plugins", ()) or ()):
        _collect_from_object(plugin, found, seen)
    for plugin in tuple(getattr(instance, "disabled_plugins", ()) or ()):
        _collect_from_object(plugin, found, seen)
    for plugin in tuple(getattr(instance, "declared_plugins", ()) or ()):
        _collect_from_object(plugin, found, seen)
    return tuple(found)


def emit_plugin_diagnostics(instance: Any) -> tuple[PluginUsageDiagnostic, ...]:
    usages = collect_plugin_usages(instance)
    diagnostics = reconcile_plugin_usage(getattr(instance, "plugin_states", ()), usages)
    previous = getattr(instance, "_plugin_diagnostic_revision", None)
    revision = tuple(
        (
            diagnostic.code,
            diagnostic.plugin,
            diagnostic.scope,
            diagnostic.status,
            diagnostic.reason,
            diagnostic.locations,
            diagnostic.behavior,
            diagnostic.remedy,
        )
        for diagnostic in diagnostics
    )
    if revision != previous:
        for diagnostic in diagnostics:
            _logger.warning(
                "%s plugin=%s scope=%s status=%s reason=%s locations=%s behavior=%s remedy=%s",
                diagnostic.code,
                diagnostic.plugin,
                diagnostic.scope,
                diagnostic.status,
                diagnostic.reason,
                ", ".join(diagnostic.locations),
                diagnostic.behavior,
                diagnostic.remedy,
            )
        instance._plugin_diagnostic_revision = revision
    instance.plugin_usages = usages
    instance.plugin_diagnostics = diagnostics
    return diagnostics


def _resolve_state(
    states: dict[tuple[str, str], PluginState], usage: PluginUsage
) -> PluginState | None:
    # Each scope carries its own states. Stack scopes already hold the states they
    # inherit from their application, so a lookup never falls back across scopes.
    return states.get((usage.plugin, usage.scope))


def _collect_from_object(
    value: Any,
    found: list[PluginUsage],
    seen: set[tuple[str, str, str, str]],
    *,
    scope: str | None = None,
) -> None:
    for usage in tuple(getattr(value, "_stackemic_plugin_usages", ()) or ()):
        if not isinstance(usage, PluginUsage):
            continue
        if scope and usage.scope == "app":
            usage = replace(usage, scope=scope)
        key = (usage.plugin, usage.kind, usage.scope, usage.source_location)
        if key not in seen:
            seen.add(key)
            found.append(usage)


def _iter_model_callables(model: Any) -> tuple[Any, ...]:
    result: list[Any] = []
    for name in dir(model):
        try:
            value = getattr(model, name)
        except Exception:
            continue
        if callable(value):
            result.append(value)
    return tuple(result)


__all__ = [
    "PluginUsageDiagnostic",
    "collect_plugin_usages",
    "emit_plugin_diagnostics",
    "reconcile_plugin_usage",
]
