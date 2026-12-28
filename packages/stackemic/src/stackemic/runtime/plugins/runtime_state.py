from __future__ import annotations

from dataclasses import replace
from typing import Any

from stackemic.runtime.plugins.diagnostics import emit_plugin_diagnostics
from stackemic.runtime.serve.context_services.audit import AuditAPI
from stackemic.runtime.serve.context_services.events import EventsAPI

from ...core.execution.policies.normalize import merge_policy_maps, normalize_policies
from ...plugins.manager import PluginManager
from ...plugins.sdk import PluginScope
from ..boot.bootstrap.plugins import BUILT_IN_POLICY_DEFAULTS
from ..boot.config.defaults import default_app_plugins


def configure_plugin_runtime_state(
    instance: Any,
    *,
    resolved_plugins: list[Any],
    scoped_runtime_plugins: list[Any],
    policy_plugins: list[Any] | None,
    request_logging: bool | dict[str, Any],
    max_body_bytes: int,
) -> None:
    app_scope = PluginScope(kind="app", id="app", name="app")
    disabled_app_names = {
        str(getattr(plugin, "name", "") or "").strip()
        for plugin in tuple(getattr(instance, "disabled_plugins", ()) or ())
    }
    app_scope_plugins = [
        plugin
        if isinstance(plugin, tuple) and len(plugin) == 3 and isinstance(plugin[0], PluginScope)
        else (
            (*plugin, "explicit")
            if isinstance(plugin, tuple) and len(plugin) == 2 and isinstance(plugin[0], PluginScope)
            else (app_scope, plugin, "explicit")
        )
        for plugin in list(resolved_plugins)
    ]
    has_installed_logging = any(
        str(getattr(entry[1], "name", "") or "").strip() == "logging"
        and isinstance(entry[0], PluginScope)
        and entry[0].kind == "app"
        and entry[0].id == "app"
        for entry in app_scope_plugins
        if isinstance(entry, tuple) and len(entry) == 3
    )
    if has_installed_logging:
        for entry in app_scope_plugins:
            if not (
                isinstance(entry, tuple)
                and len(entry) == 3
                and str(getattr(entry[1], "name", "") or "").strip() == "logging"
                and isinstance(entry[0], PluginScope)
                and entry[0].kind == "app"
                and entry[0].id == "app"
            ):
                continue
            plugin = entry[1]
            if isinstance(request_logging, dict) and hasattr(plugin, "options"):
                plugin.options = dict(request_logging)
        omitted_default_names = {"request_logging"}
        if request_logging is not False:
            omitted_default_names.add("request_id")
        elif any(
            str(entry[2]) == "explicit"
            and str(getattr(entry[1], "name", "") or "").strip() == "logging"
            for entry in app_scope_plugins
        ):
            omitted_default_names.add("request_id")
        default_plugins = [
            (app_scope, plugin, "default")
            for plugin in default_app_plugins(request_logging)
            if str(getattr(plugin, "name", "") or "").strip() not in omitted_default_names
        ]
        if request_logging is False:
            app_scope_plugins = [
                entry
                for entry in app_scope_plugins
                if not (
                    str(getattr(entry[1], "name", "") or "").strip() == "logging"
                    and str(entry[2]) == "default"
                )
            ]
    else:
        default_plugins = [
            (app_scope, plugin, "default")
            for plugin in default_app_plugins(request_logging)
            if not (
                str(getattr(plugin, "name", "") or "").strip() == "request_logging"
                and "logging" in disabled_app_names
            )
        ]
    # An explicit app-scope plugin replaces the default plugin of the same name, and a
    # disabled plugin removes it.
    explicit_names = {
        str(getattr(entry[1], "name", "") or "").strip()
        for entry in app_scope_plugins
        if isinstance(entry, tuple) and len(entry) == 3 and str(entry[2]) == "explicit"
    }
    default_plugins = [
        entry
        for entry in default_plugins
        if str(getattr(entry[1], "name", "") or "").strip()
        not in explicit_names | disabled_app_names
    ]
    all_plugins = default_plugins + app_scope_plugins + list(scoped_runtime_plugins or [])
    instance._plugin_manager = PluginManager(
        all_plugins,
        disabled_states=tuple(getattr(instance, "plugin_states", ()) or ()),
    )
    instance.plugins = list(instance._plugin_manager.plugins)
    instance.policy_plugins = list(policy_plugins or [])
    instance.max_body_bytes = int(max_body_bytes)

    instance.middlewares = []
    instance.provided_runtime_capabilities = set()

    instance.request_logging = request_logging
    instance.exception_handlers = {}
    instance._auth_runtime = None
    instance._auth_runtimes = {}
    instance._auth_policies = {}
    instance._rate_limit_policies = {}

    instance._plugin_manager.build(
        instance,
        database_backend=getattr(
            getattr(instance, "database_runtime", None), "backend_name", "unknown"
        ),
        base_model=getattr(instance, "base_model", object),
        project_key=getattr(instance, "project_key", None),
        adapter_names=tuple(adapter.name for adapter in getattr(instance, "adapters", {}).values()),
        primary_adapter_name=getattr(
            getattr(instance, "adapters", {}).get(
                getattr(instance, "primary_adapter_name", ""), None
            ),
            "name",
            "",
        ),
    )
    instance._plugin_manager.configure(instance)
    instance.plugin_states = tuple(
        replace(state, status="ready") if state.status == "selected" else state
        for state in tuple(getattr(instance, "plugin_states", ()) or ())
    )
    if getattr(instance, "runtime_state", None) is not None:
        instance.runtime_state.plugin_states = instance.plugin_states
    instance.provided_runtime_capabilities = set(instance._plugin_manager.provided_capabilities())
    instance.events = EventsAPI(instance)
    instance.audit = AuditAPI(instance)
    scoped_defaults = instance._plugin_manager.default_policies_by_scope(instance)
    app_scope_defaults = scoped_defaults.get("app", {})
    if app_scope_defaults:
        plugin_defaults = normalize_policies(app_scope_defaults)
        built_in = normalize_policies(BUILT_IN_POLICY_DEFAULTS)
        instance.policy_defaults = merge_policy_maps(
            normalize_policies(instance.policy_defaults), plugin_defaults
        )
        # A plugin that repeats the built-in default, as ``Auth`` does, restricts nothing.
        instance.authored_policy_names = instance.authored_policy_names | {
            name for name, config in plugin_defaults.items() if config != built_in.get(name)
        }
    for stack_cls in getattr(instance, "_stacks", []):
        scope_id = str(getattr(stack_cls, "_stack_scope_id", "") or "")
        setattr(stack_cls, "_stack_policy_defaults", dict(scoped_defaults.get(scope_id, {})))
    instance.policy_plugins.extend(instance._plugin_manager.policy_plugins(instance))
    instance.request_preflights = instance._plugin_manager.request_preflights()
    emit_plugin_diagnostics(instance)


__all__ = ["configure_plugin_runtime_state"]
