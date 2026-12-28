"""One-pass installed/default/explicit plugin selection."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from stackemic.plugins.sdk import (
    Plugin,
    PluginConfigurationError,
    PluginProvider,
    PluginScope,
    PluginState,
    PluginStateStatus,
    PluginUsage,
    discover_plugin_providers,
    is_plugin_instance,
    plugin_identity,
)


@dataclass(frozen=True)
class PluginSelection:
    entries: tuple[tuple[PluginScope, Plugin, str], ...]
    states: tuple[PluginState, ...]
    usages: tuple[PluginUsage, ...] = ()

    @property
    def plugins(self) -> tuple[Plugin, ...]:
        return tuple(plugin for _scope, plugin, _source in self.entries)


def resolve_plugin_selection(
    *,
    explicit: Iterable[Any] = (),
    disabled: Iterable[Any] = (),
    providers: Iterable[PluginProvider] | None = None,
    scope: PluginScope | None = None,
) -> PluginSelection:
    """Resolve one scope without shared instances or a second discovery pass."""
    current_scope = scope or PluginScope(kind="app", id="app", name="app")
    explicit_plugins = _normalize_objects(explicit, label="plugins")
    disabled_plugins = _normalize_objects(disabled, label="disabled_plugins")
    explicit_by_name: dict[str, Plugin] = {}
    for plugin in explicit_plugins:
        name = plugin_identity(plugin)
        _ensure_plugin_scope(plugin, current_scope)
        if name in explicit_by_name:
            raise PluginConfigurationError(
                f"Duplicate explicit plugin name '{name}' in scope '{current_scope.name}'."
            )
        explicit_by_name[name] = plugin

    disabled_by_name: dict[str, Plugin] = {}
    for plugin in disabled_plugins:
        name = plugin_identity(plugin)
        if name in disabled_by_name:
            raise PluginConfigurationError(
                f"Duplicate disabled plugin name '{name}' in scope '{current_scope.name}'."
            )
        disabled_by_name[name] = plugin
        _disable_object(plugin)

    provider_list = tuple(providers) if providers is not None else discover_plugin_providers()
    provider_by_name: dict[str, PluginProvider] = {}
    for provider in provider_list:
        identity = provider.metadata.identity
        if identity in provider_by_name:
            raise PluginConfigurationError(
                f"Conflicting installed plugin providers for '{identity}'."
            )
        provider_by_name[identity] = provider

    entries: list[tuple[PluginScope, Plugin, str]] = []
    states: list[PluginState] = []
    usages: list[PluginUsage] = []
    selected_names: set[str] = set()

    for identity, plugin in explicit_by_name.items():
        if identity in disabled_by_name:
            _disable_object(plugin)
            disabled_plugin = disabled_by_name[identity]
            usages.append(
                PluginUsage(
                    plugin=identity,
                    kind="inactive-customization",
                    scope=current_scope.id,
                    source_location=(
                        f"{type(disabled_plugin).__module__}:{type(disabled_plugin).__qualname__}"
                    ),
                    owner=type(disabled_plugin).__qualname__,
                )
            )
            candidate = provider_by_name.get(identity)
            states.append(
                PluginState(
                    identity=identity,
                    scope=current_scope,
                    status="disabled",
                    source="disabled",
                    plugin=plugin,
                    distribution=candidate.metadata.distribution if candidate else None,
                    entry_point=candidate.metadata.entry_point if candidate else None,
                    reason="explicit disable wins over explicit customization",
                )
            )
            continue
        entries.append((current_scope, plugin, "explicit"))
        selected_names.add(identity)
        usages.append(
            PluginUsage(
                plugin=identity,
                kind="plugin-selection",
                scope=current_scope.id,
                source_location=_plugin_source_location(plugin),
                owner=type(plugin).__qualname__,
                details={"source": "explicit"},
            )
        )
        candidate = provider_by_name.get(identity)
        status, reason = _plugin_readiness(plugin)
        states.append(
            PluginState(
                identity=identity,
                scope=current_scope,
                status=status,
                source="explicit",
                plugin=plugin,
                distribution=candidate.metadata.distribution if candidate else None,
                entry_point=candidate.metadata.entry_point if candidate else None,
                reason=(
                    reason
                    or (
                        "explicit object overrides installed default"
                        if candidate
                        else "local plugin"
                    )
                ),
            )
        )

    for identity in sorted(provider_by_name):
        provider = provider_by_name[identity]
        if current_scope.kind not in provider.metadata.scopes:
            continue
        if identity in disabled_by_name:
            if identity in explicit_by_name:
                continue
            disabled_object = disabled_by_name[identity]
            states.append(
                PluginState(
                    identity=identity,
                    scope=current_scope,
                    status="disabled",
                    source="disabled",
                    plugin=disabled_object,
                    distribution=provider.metadata.distribution,
                    entry_point=provider.metadata.entry_point,
                    reason="explicit object disable",
                )
            )
            continue
        if identity in selected_names:
            continue
        try:
            created = provider.create()
        except Exception as exc:
            raise ImportError(
                f"Failed to initialize installed plugin provider '{identity}' from "
                f"distribution '{provider.metadata.distribution or '<unknown>'}': {exc}"
            ) from exc
        if created is None:
            states.append(
                PluginState(
                    identity=identity,
                    scope=current_scope,
                    status="configuration-required",
                    source="installed",
                    distribution=provider.metadata.distribution,
                    entry_point=provider.metadata.entry_point,
                    reason="provider constructor requires user configuration",
                )
            )
            continue
        resolved_identity = plugin_identity(created)
        if resolved_identity != identity:
            raise PluginConfigurationError(
                f"Installed plugin provider '{provider.metadata.entry_point}' resolved identity "
                f"'{resolved_identity}', expected '{identity}'."
            )
        entries.append((current_scope, created, "default"))
        selected_names.add(identity)
        status, reason = _plugin_readiness(created)
        states.append(
            PluginState(
                identity=identity,
                scope=current_scope,
                status=status,
                source="installed",
                plugin=created,
                distribution=provider.metadata.distribution,
                entry_point=provider.metadata.entry_point,
                reason=reason or "installed default",
            )
        )

    for identity, plugin in disabled_by_name.items():
        if identity not in provider_by_name and identity not in explicit_by_name:
            states.append(
                PluginState(
                    identity=identity,
                    scope=current_scope,
                    status="disabled",
                    source="disabled",
                    plugin=plugin,
                    reason="explicit object disable",
                )
            )

    states.sort(key=lambda item: (item.scope.id, item.identity))
    return PluginSelection(entries=tuple(entries), states=tuple(states), usages=tuple(usages))


def _normalize_objects(values: Iterable[Any], *, label: str) -> tuple[Plugin, ...]:
    result: list[Plugin] = []
    for index, value in enumerate(values or ()):
        if not is_plugin_instance(value):
            raise PluginConfigurationError(
                f"{label}[{index}] must be an initialized Plugin object implementing build(ctx)."
            )
        result.append(value)
    return tuple(result)


def _plugin_readiness(plugin: Plugin) -> tuple[PluginStateStatus, str]:
    checker = getattr(plugin, "is_ready", None)
    if not callable(checker):
        return "selected", ""
    try:
        ready = checker()
    except Exception as exc:
        return "configuration-required", f"readiness check failed: {exc}"
    if isinstance(ready, tuple):
        ok, reason = bool(ready[0]), str(ready[1] or "")
    else:
        ok, reason = bool(ready), ""
    return ("selected", "") if ok else ("configuration-required", reason or "provider is not ready")


def _ensure_plugin_scope(plugin: Plugin, scope: PluginScope) -> None:
    supported = tuple(
        str(value or "").strip()
        for value in (getattr(plugin, "__stackemic_provider_scopes__", ("app", "stack")) or ())
    )
    if scope.kind not in supported:
        identity = plugin_identity(plugin)
        raise PluginConfigurationError(
            f"Plugin '{identity}' does not support '{scope.kind}' scope; "
            f"supported scopes: {', '.join(supported) or '<none>'}."
        )


def _disable_object(plugin: Plugin) -> None:
    disable = getattr(plugin, "disable", None)
    if callable(disable):
        disable()
        return
    if hasattr(plugin, "enabled"):
        try:
            setattr(plugin, "enabled", False)
        except Exception:
            pass


def _plugin_source_location(plugin: Plugin) -> str:
    plugin_type = type(plugin)
    return f"{plugin_type.__module__}:{plugin_type.__qualname__}"


__all__ = ["PluginSelection", "resolve_plugin_selection"]
