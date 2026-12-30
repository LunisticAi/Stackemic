from __future__ import annotations

import inspect
import re
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, replace
from typing import Any, AsyncIterator, Callable, Iterable, Iterator, Mapping, NoReturn

from ..adapters.sdk import to_json_compatible
from ..core.execution.policies.contracts import PolicyPlugin
from .sdk import (
    CallContext,
    ChangeHook,
    ClientSurfaceContribution,
    MainProcessState,
    NetworkTask,
    Plugin,
    PluginContext,
    PluginContribution,
    PluginScope,
    PluginTable,
    PrivateMethodBinding,
    Requirement,
    is_plugin_instance,
    plugin_options,
)

_HEADER_NAME = re.compile(r"^[A-Za-z0-9-]{1,64}$")
MiddlewareSpec = tuple[type[Any], dict[str, Any]]
ExceptionHandlerMap = dict[type[Exception], Callable[..., Any]]
HandlerWrapper = Callable[[Callable[..., Any], Any], Callable[..., Any]]
PluginEntry = Plugin | tuple[PluginScope, Plugin] | tuple[PluginScope, Plugin, str]


class ApplicationRuntimeView:
    """Application-scoped view over one merged root runtime."""

    def __init__(self, root: Any, source: Any, application_id: str) -> None:
        self._runtime_root = root
        self._source_application = source
        self._application_id = application_id

    @property
    def name(self) -> str:
        return self._application_id

    @property
    def ctx(self) -> Any:
        return getattr(self._source_application, "ctx", None)

    @property
    def _stacks(self) -> Any:
        return getattr(self._source_application, "_stacks", ())

    @property
    def config(self) -> Any:
        return getattr(self._source_application, "config", None)

    def __getattr__(self, name: str) -> Any:
        try:
            return getattr(self._runtime_root, name)
        except AttributeError:
            return getattr(self._source_application, name)


class PluginProviders(dict[str, Plugin]):
    def __getattr__(self, name: str) -> Plugin:
        try:
            return self[name]
        except KeyError:
            raise AttributeError(f"PluginProviders has no plugin named '{name}'")

    def __dir__(self) -> list[str]:
        return sorted(self.keys())


@dataclass(frozen=True)
class ScopedPolicyPlugin(PolicyPlugin):
    scope: PluginScope
    plugin: PolicyPlugin

    @property
    def name(self) -> str:  # type: ignore[override]
        return self.plugin.name

    @property
    def identity(self) -> bool:  # type: ignore[override]
        return self.plugin.identity

    def for_connection(self) -> PolicyPlugin:
        return replace(self, plugin=self.plugin.for_connection())

    def _matches_scope(self, context: Any) -> bool:
        if self.scope.kind == "app":
            if self.scope.id == "app":
                return True
            application_id = self.scope.id.removeprefix("application:")
            route_spec = getattr(context, "route_spec", None)
            return getattr(route_spec, "application_id", None) == application_id
        route_spec = getattr(context, "route_spec", None)
        return getattr(route_spec, "stack_scope_id", None) == self.scope.id

    def before(self, context: Any, config: dict[str, Any]) -> Any:
        if not self._matches_scope(context):
            return None
        return self.plugin.before(context, config)

    def after(self, context: Any, config: dict[str, Any]) -> Any:
        if not self._matches_scope(context):
            return None
        return self.plugin.after(context, config)

    def on_error(self, context: Any, config: dict[str, Any]) -> Any:
        if not self._matches_scope(context):
            return None
        return self.plugin.on_error(context, config)

    def finalize(self, context: Any, config: dict[str, Any]) -> Any:
        if not self._matches_scope(context):
            return None
        return self.plugin.finalize(context, config)


@dataclass(frozen=True)
class ScopedRequestPreflight:
    scope: PluginScope
    preflight: Any

    @property
    def name(self) -> str:
        return str(getattr(self.preflight, "name", ""))

    def matches(self, route_spec: Any) -> bool:
        application_id = str(getattr(route_spec, "application_id", "") or "root")
        if self.scope.kind == "app":
            expected = (
                "root" if self.scope.id == "app" else self.scope.id.removeprefix("application:")
            )
            if application_id != expected:
                return False
        elif getattr(route_spec, "stack_scope_id", None) != self.scope.id:
            return False
        matcher = getattr(self.preflight, "matches", None)
        return bool(matcher(route_spec)) if callable(matcher) else True

    def prepare(self, *args: Any, **kwargs: Any) -> Any:
        return self.preflight.prepare(*args, **kwargs)

    def complete(self, *args: Any, **kwargs: Any) -> Any:
        return self.preflight.complete(*args, **kwargs)

    def abort(self, *args: Any, **kwargs: Any) -> Any:
        return self.preflight.abort(*args, **kwargs)


class PluginManager:
    def __init__(
        self,
        plugins: Iterable[PluginEntry] | None = None,
        *,
        disabled_states: Iterable[Any] | None = None,
    ) -> None:
        app_scope = PluginScope(kind="app", id="app", name="app")
        self._entries: list[tuple[PluginScope, Plugin, str]] = []
        self._disabled_plugins: frozenset[tuple[str, str, str]] = frozenset(
            (
                str(getattr(state.scope, "kind", "app")),
                str(getattr(state.scope, "id", "app")),
                str(getattr(state, "identity", "")).strip(),
            )
            for state in (disabled_states or ())
            if str(getattr(state, "status", "")) == "disabled"
            and str(getattr(state, "identity", "")).strip()
        )
        seen_names: set[tuple[str, str]] = set()

        for index, entry in enumerate(plugins or ()):  # type: ignore[arg-type]
            scope = app_scope
            source = "explicit"
            plugin: Any = entry
            if isinstance(entry, tuple) and len(entry) == 2 and isinstance(entry[0], PluginScope):
                scope, plugin = entry
            elif isinstance(entry, tuple) and len(entry) == 3 and isinstance(entry[0], PluginScope):
                scope, plugin, raw_source = entry
                source = str(raw_source or "").strip() or "explicit"
                if source not in {"default", "explicit"}:
                    raise ValueError("Plugin application source must be 'default' or 'explicit'.")

            if not is_plugin_instance(plugin):
                raise TypeError(
                    f"plugins[{index}] must be a Plugin instance implementing build(ctx)."
                )

            normalized_name = str(getattr(plugin, "name", "")).strip()
            if not normalized_name:
                raise ValueError("Plugin name must be a non-empty string.")
            name_key = (scope.id, normalized_name)
            if name_key in seen_names:
                raise ValueError(
                    f"Duplicate plugin name '{normalized_name}' in scope '{scope.name}'."
                )
            seen_names.add(name_key)
            self._entries.append((scope, plugin, source))

        self._built: tuple[tuple[PluginScope, Plugin, str, PluginContribution], ...] = ()
        self._plugin_providers: PluginProviders | None = None
        self._application_views: dict[str, ApplicationRuntimeView] = {}

    def _scope_app(self, app: Any, scope: PluginScope) -> Any:
        if scope.kind != "app" or scope.id == "app":
            return app
        application_id = scope.id.removeprefix("application:")
        view = self._application_views.get(application_id)
        if view is not None:
            return view
        applications = getattr(app, "apps", None)
        handle = applications.get(application_id) if applications is not None else None
        source = getattr(handle, "source", app)
        view = ApplicationRuntimeView(app, source, application_id)
        self._application_views[application_id] = view
        return view

    @staticmethod
    def _stable_plugin_application_id(scope: PluginScope, plugin_name: str) -> str:
        return f"{getattr(scope, 'kind', 'app')}:{getattr(scope, 'id', 'app')}:{plugin_name}"

    @staticmethod
    def _plugin_contribution_kinds(contribution: Any) -> list[str]:
        mapping = {
            "call_context": "call_context",
            "main_process_state": "main_process_state",
            "model_augmentations": "model_augmentations",
            "tables": "tables",
            "on_change": "on_change",
            "network_tasks": "network_tasks",
            "forwarded_headers": "forwarded_headers",
            "default_policies": "default_policies",
            "policy_plugins": "policy_plugins",
            "middlewares": "middlewares",
            "exception_handlers": "exception_handlers",
            "handler_wrappers": "handler_wrappers",
            "readiness": "readiness",
            "lifespan": "lifespan",
            "runtime_initializers": "runtime_initializers",
            "private_method_bindings": "private_method_bindings",
            "client_surfaces": "client_surfaces",
            "adapter_extensions": "adapter_extensions",
            "requirements": "requirements",
            "provided_capabilities": "provided_capabilities",
            "request_preflights": "request_preflights",
        }
        kinds: list[str] = []
        for attr, label in mapping.items():
            value = getattr(contribution, attr, None)
            if value:
                kinds.append(label)
        return kinds

    @staticmethod
    def _serialize_scope(scope: Any) -> dict[str, Any]:
        return {
            "kind": str(getattr(scope, "kind", "app")),
            "id": str(getattr(scope, "id", "app")),
            "name": str(getattr(scope, "name", "app")),
            "stack_name": getattr(scope, "stack_name", None),
        }

    @property
    def plugins(self) -> tuple[Plugin, ...]:
        return tuple(plugin for _, plugin, _source in self._entries)

    def is_plugin_disabled(
        self,
        name: str,
        *,
        scope_id: str | None = None,
        application_id: str | None = None,
    ) -> bool:
        normalized = str(name).strip()
        if not normalized:
            return False
        if scope_id and ("stack", str(scope_id), normalized) in self._disabled_plugins:
            return True
        normalized_application = str(application_id or "").strip()
        if normalized_application in {"", "root"}:
            normalized_application = "app"
        elif not normalized_application.startswith("application:"):
            normalized_application = f"application:{normalized_application}"
        if ("app", normalized_application, normalized) in self._disabled_plugins:
            return True
        return ("app", "app", normalized) in self._disabled_plugins

    def get_plugin(
        self,
        name: str,
        *,
        scope_id: str | None = None,
        application_id: str | None = None,
    ) -> Plugin | None:
        normalized = str(name).strip()
        if self.is_plugin_disabled(
            normalized,
            scope_id=scope_id,
            application_id=application_id,
        ):
            return None
        if scope_id:
            for scope, plugin, _source in self._entries:
                if scope.id == scope_id and str(getattr(plugin, "name", "")).strip() == normalized:
                    return plugin
        normalized_application = str(application_id or "").strip()
        if normalized_application and normalized_application != "root":
            if not normalized_application.startswith("application:"):
                normalized_application = f"application:{normalized_application}"
            for scope, plugin, _source in self._entries:
                if (
                    scope.kind == "app"
                    and scope.id == normalized_application
                    and str(getattr(plugin, "name", "")).strip() == normalized
                ):
                    return plugin
        for _scope, plugin, _source in self._entries:
            if _scope.kind != "app" or _scope.id != "app":
                continue
            if str(getattr(plugin, "name", "")).strip() == normalized:
                return plugin
        return None

    @property
    def plugin_providers(self) -> PluginProviders:
        if self._plugin_providers is None:
            mapping: dict[str, Plugin] = {}
            for scope, plugin, _source in self._entries:
                if scope.kind == "app" and scope.id != "app":
                    continue
                name = str(getattr(plugin, "name", "")).strip()
                if name:
                    mapping[name] = plugin
            self._plugin_providers = PluginProviders(mapping)
        return self._plugin_providers

    def apply_plugin_providers(self, instance: Any) -> PluginProviders:
        providers = self.plugin_providers
        instance.plugins = providers
        return providers

    def build(
        self,
        app: Any,
        *,
        database_backend: str,
        base_model: type[Any],
        project_key: str | None,
        adapter_names: tuple[str, ...],
        primary_adapter_name: str,
    ) -> None:
        built: list[tuple[PluginScope, Plugin, str, PluginContribution]] = []
        for scope, plugin, source in self._entries:
            scoped_app = self._scope_app(app, scope)
            ctx = PluginContext(
                app=scoped_app,
                scope=scope,
                phase="runtime",
                database_backend=database_backend,
                base_model=base_model,
                project_key=project_key,
                adapter_names=tuple(adapter_names),
                primary_adapter_name=primary_adapter_name,
            )
            cache = getattr(app, "_plugin_model_contributions", None)
            cache_key = (scope.id, id(plugin))
            contribution = cache.get(cache_key) if isinstance(cache, dict) else None
            if contribution is None or bool(getattr(contribution, "runtime_build_required", False)):
                contribution = plugin.build(ctx)
            if not isinstance(contribution, PluginContribution):
                raise TypeError(
                    f"Plugin '{plugin.name}' returned PluginContribution, got {type(contribution).__name__}."
                )
            if not isinstance(contribution.adapter_extensions, Mapping):
                raise TypeError(
                    f"Plugin '{plugin.name}' adapter_extensions must be a mapping of adapter name to extension object."
                )
            built.append((scope, plugin, source, contribution))
        self._built = tuple(built)
        self.validate_requirements_preconfigure(app)

    def provided_capabilities(self) -> set[str]:
        provided: set[str] = set()
        for scope, _plugin, _source, contribution in self._built:
            if scope.kind == "app" and scope.id != "app":
                continue
            for name in getattr(contribution, "provided_capabilities", ()) or ():
                normalized = str(name).strip()
                if normalized:
                    provided.add(normalized)
        return provided

    def plugin_tables(self) -> tuple[PluginTable, ...]:
        """Every plugin table. One table object given twice is kept once."""

        by_name: dict[str, PluginTable] = {}
        for _scope, _plugin, _source, contribution in self._built:
            for item in contribution.tables:
                known = by_name.get(item.table.name)
                if known is None:
                    by_name[item.table.name] = item
                elif known.table is not item.table:
                    raise ValueError(
                        f"Two plugins define different tables named {item.table.name!r}."
                    )
        return tuple(by_name.values())

    def call_contexts(self) -> tuple[CallContext, ...]:
        return tuple(
            item
            for _scope, _plugin, _source, contribution in self._built
            for item in contribution.call_context
        )

    def main_process_states(self) -> tuple[MainProcessState, ...]:
        """The order is the same in every process that loads the application."""

        return tuple(
            item
            for _scope, _plugin, _source, contribution in self._built
            for item in contribution.main_process_state
        )

    def change_hooks(self) -> tuple[ChangeHook, ...]:
        return tuple(
            hook
            for _scope, _plugin, _source, contribution in self._built
            for hook in contribution.on_change
        )

    def network_tasks(self) -> tuple[NetworkTask, ...]:
        found: dict[str, NetworkTask] = {}
        for _scope, _plugin, _source, contribution in self._built:
            for item in contribution.network_tasks:
                if item.name in found:
                    raise ValueError(f"Two plugins define the network task {item.name!r}.")
                found[item.name] = item
        return tuple(found.values())

    def forwarded_headers(self) -> frozenset[str]:
        names: set[str] = set()
        for _scope, _plugin, _source, contribution in self._built:
            for name in contribution.forwarded_headers:
                if not isinstance(name, str) or _HEADER_NAME.fullmatch(name) is None:
                    raise ValueError(f"Invalid forwarded header name {name!r}.")
                names.add(name.lower())
        return frozenset(names)

    def _required(self, app: Any) -> Iterator[tuple[str, Requirement]]:
        """Yield each required item with the label of the plugin or Orbit that declares it."""
        for scope, plugin, _source, contribution in self._built:
            if scope.kind == "app" and scope.id != "app":
                continue
            for requirement in contribution.requirements:
                if requirement.required:
                    yield f"plugin '{plugin.name}' in scope '{scope.name}'", requirement
        for slug, orbit in getattr(app, "orbits", {}).items():
            for requirement in orbit.requirements:
                if requirement.required:
                    yield f"Orbit '{slug}'", requirement

    @staticmethod
    def _refuse_missing(owner: str, requirement: Requirement) -> NoReturn:
        raise RuntimeError(
            f"Requirement missing for {owner}: "
            f"{requirement.kind}='{requirement.name}'. {requirement.reason}"
        )

    def validate_requirements_preconfigure(self, app: Any) -> None:
        present: dict[str, set[str]] = {
            "adapter": {str(name) for name in getattr(app, "adapters", {})},
            "plugin": {
                str(getattr(plugin, "name", "")).strip()
                for _scope, plugin, _source, _contribution in self._built
            },
            "orbit": set(getattr(app, "orbits", {})),
        }
        for owner, requirement in self._required(app):
            if requirement.kind in present and requirement.name not in present[requirement.kind]:
                self._refuse_missing(owner, requirement)

    def validate_requirements_postconfigure(self, app: Any) -> None:
        provided = self.provided_capabilities()
        has_capability = getattr(app, "has_runtime_capability", None)
        for owner, requirement in self._required(app):
            if requirement.kind != "runtime_capability" or requirement.name in provided:
                continue
            if not (callable(has_capability) and has_capability(requirement.name)):
                self._refuse_missing(owner, requirement)

    def configure(self, app: Any) -> None:
        for scope, plugin, _source, contribution in self._built:
            scoped_app = self._scope_app(app, scope)
            for initializer in contribution.runtime_initializers:
                initializer(scoped_app, scope)
        self.validate_requirements_postconfigure(app)

    def bind_private_method_capabilities(
        self,
        app: Any,
        managed_execution: Any,
    ) -> None:
        """Validate and bind each plugin's exact private method allowlist."""
        for scope, plugin, _source, contribution in self._built:
            bindings = contribution.private_method_bindings
            if not isinstance(bindings, tuple):
                raise TypeError(f"Plugin '{plugin.name}' private_method_bindings must be a tuple.")
            for binding in bindings:
                if not isinstance(binding, PrivateMethodBinding):
                    raise TypeError(
                        f"Plugin '{plugin.name}' returned an invalid private method binding."
                    )
                capability = managed_execution.restricted_private_invoker(
                    plugin_application_id=self._stable_plugin_application_id(
                        scope,
                        str(plugin.name),
                    ),
                    scope=scope,
                    methods=binding.methods,
                    allow_cross_scope=binding.allow_cross_scope,
                )
                result = binding.bind(capability)
                if inspect.isawaitable(result):
                    close = getattr(result, "close", None)
                    if callable(close):
                        close()
                    raise TypeError(
                        f"Plugin '{plugin.name}' private method bind callback must be synchronous."
                    )

    def has_lifespan_hooks(self) -> bool:
        return any(bool(contribution.lifespan) for _, _, _, contribution in self._built)

    def default_policies_by_scope(self, _app: Any) -> dict[str, dict[str, Any]]:
        merged: dict[str, dict[str, Any]] = {}
        for scope, _plugin, _source, contribution in self._built:
            for scope_id, defaults in contribution.default_policies:
                if not isinstance(defaults, Mapping):
                    raise TypeError("Plugin default policies must be a mapping.")
                merged.setdefault(str(scope_id or scope.id), {}).update(dict(defaults))
        return merged

    def policy_plugins(self, _app: Any) -> list[PolicyPlugin]:
        resolved: list[PolicyPlugin] = []
        for scope, plugin, _source, contribution in self._built:
            for policy_plugin in contribution.policy_plugins:
                if not isinstance(policy_plugin, PolicyPlugin):
                    raise TypeError(
                        f"Plugin '{plugin.name}' returned non-PolicyPlugin: {policy_plugin!r}"
                    )
                resolved.append(ScopedPolicyPlugin(scope=scope, plugin=policy_plugin))
        return resolved

    def request_preflights(self) -> tuple[ScopedRequestPreflight, ...]:
        resolved: list[ScopedRequestPreflight] = []
        for scope, plugin, _source, contribution in self._built:
            for preflight in contribution.request_preflights:
                name = str(getattr(preflight, "name", "")).strip()
                if not name:
                    raise TypeError(
                        f"Plugin '{plugin.name}' returned request preflight without a name."
                    )
                for method_name in ("prepare", "complete", "abort"):
                    if not callable(getattr(preflight, method_name, None)):
                        raise TypeError(
                            f"Plugin '{plugin.name}' request preflight must define {method_name}()."
                        )
                resolved.append(ScopedRequestPreflight(scope=scope, preflight=preflight))
        return tuple(resolved)

    def middlewares(self, _app: Any) -> list[MiddlewareSpec]:
        resolved: list[MiddlewareSpec] = []
        for scope, plugin, _source, contribution in self._built:
            if scope.kind == "app" and scope.id != "app":
                continue
            for middleware_class, options in contribution.middlewares:
                if not isinstance(middleware_class, type):
                    raise TypeError(f"Plugin '{plugin.name}' returned invalid middleware class.")
                if not isinstance(options, dict):
                    raise TypeError(f"Plugin '{plugin.name}' returned non-dict middleware options.")
                resolved.append((middleware_class, dict(options)))
        return resolved

    def exception_handlers(self, _app: Any) -> ExceptionHandlerMap:
        merged: ExceptionHandlerMap = {}
        for scope, plugin, _source, contribution in self._built:
            if scope.kind == "app" and scope.id != "app":
                continue
            for handlers in contribution.exception_handlers:
                if not isinstance(handlers, Mapping):
                    raise TypeError(
                        f"Plugin '{plugin.name}' returned invalid exception handler map."
                    )
                for exc_type, handler in handlers.items():
                    if not isinstance(exc_type, type) or not issubclass(exc_type, Exception):
                        raise TypeError(
                            f"Plugin '{plugin.name}' returned invalid exception type key."
                        )
                    if not callable(handler):
                        raise TypeError(
                            f"Plugin '{plugin.name}' returned non-callable exception handler."
                        )
                    merged[exc_type] = handler
        return merged

    def handler_wrappers(self, _app: Any) -> list[HandlerWrapper]:
        wrappers: list[HandlerWrapper] = []
        for scope, plugin, _source, contribution in self._built:
            if scope.kind == "app" and scope.id != "app":
                continue
            for wrapper in contribution.handler_wrappers:
                if not callable(wrapper):
                    raise TypeError(
                        f"Plugin '{plugin.name}' returned a non-callable handler wrapper."
                    )
                wrappers.append(wrapper)
        return wrappers

    def adapter_extensions(self) -> dict[str, tuple[Any, ...]]:
        resolved: dict[str, list[Any]] = {}
        for _scope, _plugin, _source, contribution in self._built:
            for adapter_name, extensions in dict(contribution.adapter_extensions).items():
                resolved.setdefault(str(adapter_name), []).extend(tuple(extensions))
        return {name: tuple(values) for name, values in resolved.items()}

    def client_surfaces(self) -> tuple[ClientSurfaceContribution, ...]:
        """Aggregate active client-surface contributions without serializing callbacks."""
        merged: dict[str, ClientSurfaceContribution] = {}
        for scope, plugin, _source, contribution in self._built:
            raw_contributions = getattr(contribution, "client_surfaces", ())
            if not isinstance(raw_contributions, tuple):
                raise TypeError(f"Plugin '{plugin.name}' client_surfaces must be a tuple.")
            for surface in raw_contributions:
                if not isinstance(surface, ClientSurfaceContribution):
                    raise TypeError(
                        f"Plugin '{plugin.name}' returned an invalid client surface contribution."
                    )
                existing = merged.get(surface.name)
                if existing is None:
                    merged[surface.name] = surface
                    continue
                if existing.version != surface.version:
                    raise ValueError(
                        f"Conflicting client surface contribution owner for '{surface.name}': "
                        "versions differ."
                    )
                if existing.project is not surface.project:
                    raise ValueError(
                        f"Conflicting client surface contribution owner for '{surface.name}': "
                        "project callbacks differ."
                    )
                if existing.validate is not surface.validate:
                    raise ValueError(
                        f"Conflicting client surface contribution owner for '{surface.name}': "
                        "validate callbacks differ."
                    )
                if existing.select is not surface.select:
                    raise ValueError(
                        f"Conflicting client surface contribution owner for '{surface.name}': "
                        "select callbacks differ."
                    )
                merged[surface.name] = ClientSurfaceContribution(
                    name=existing.name,
                    version=existing.version,
                    specs=existing.specs + surface.specs,
                    project=existing.project,
                    validate=existing.validate,
                    select=existing.select,
                )
        return tuple(merged.values())

    def describe_applications(self) -> tuple[dict[str, Any], ...]:
        applications: list[dict[str, Any]] = []
        for scope, plugin, source, contribution in self._built:
            plugin_name = str(getattr(plugin, "name", "") or "").strip()
            if not plugin_name:
                raise TypeError("Plugin applications require a non-empty plugin name.")
            applications.append(
                {
                    "id": self._stable_plugin_application_id(scope, plugin_name),
                    "name": plugin_name,
                    "class_name": type(plugin).__name__,
                    "module": type(plugin).__module__,
                    "source": source,
                    "scope": self._serialize_scope(scope),
                    "contribution_kinds": self._plugin_contribution_kinds(contribution),
                    "adapter_extensions": to_json_compatible(
                        dict(getattr(contribution, "adapter_extensions", {}) or {})
                    ),
                    "options": to_json_compatible(plugin_options(plugin)),
                    "requirements": [item.describe() for item in contribution.requirements],
                }
            )
        return tuple(applications)

    async def evaluate_readiness(self, app: Any) -> tuple[bool, str]:
        for scope, _plugin, _source, contribution in self._built:
            scoped_app = self._scope_app(app, scope)
            for check in contribution.readiness:
                result = check.run(scoped_app)
                if inspect.isawaitable(result):
                    result = await result
                if isinstance(result, tuple):
                    ok, code = bool(result[0]), str(result[1] or check.failure_code)
                else:
                    ok, code = bool(result), check.failure_code
                if not ok:
                    return False, code
        return True, "ok"

    @asynccontextmanager
    async def lifespan(self, app: Any) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            for scope, _plugin, _source, contribution in self._built:
                scoped_app = self._scope_app(app, scope)
                for hook in contribution.lifespan:
                    await stack.enter_async_context(hook(scoped_app))
            yield


__all__ = [
    "ExceptionHandlerMap",
    "HandlerWrapper",
    "MiddlewareSpec",
    "PluginManager",
    "PluginProviders",
    "ScopedPolicyPlugin",
    "ScopedRequestPreflight",
]
