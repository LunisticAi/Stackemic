from __future__ import annotations

import re
import warnings
from collections.abc import AsyncIterator, Iterable, Mapping, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass, replace
from typing import Any

from stackemic.core.contracts.applications import (
    App,
    ApplicationHandle,
    ApplicationMode,
    ApplicationRegistry,
)
from stackemic.core.contracts.class_arguments import object_from_class
from stackemic.core.stacks.identity import PublicNames
from stackemic.mesh import Network, NetworkConfigError, NetworkContribution
from stackemic.mesh.admission import JobPolicy
from stackemic.mesh.routing import most_room
from stackemic.plugins.sdk import ConfiguredPlugin, PluginScope
from stackemic.runtime.boot.app.composition_resolution import ResolvedFactoryComposition
from stackemic.runtime.services.schema_management.target import require_separate_database_files

_APPLICATION_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_-]*$")
_APPLICATION_REGISTRY_RESERVED_NAMES = {"get", "items", "keys", "values"}


def _clone_composed_plugin(plugin: Any, application_name: str) -> Any:
    try:
        if isinstance(plugin, ConfiguredPlugin):
            shared_options = set(
                getattr(plugin.__class__, "__stackemic_shared_option_names__", ()) or ()
            )
            options = {
                field.name: (
                    getattr(plugin, field.name)
                    if field.name in shared_options
                    else _copy_plugin_option(getattr(plugin, field.name))
                )
                for field in plugin.__class__.__option_fields__
            }
            return type(plugin)(**options)
        return deepcopy(plugin)
    except Exception as exc:
        plugin_name = str(getattr(plugin, "name", type(plugin).__name__))
        raise TypeError(
            f"Application '{application_name}' plugin '{plugin_name}' cannot be cloned for "
            f"merge mode. Plugin instances must support independent runtime state: {exc}"
        ) from exc


def _copy_plugin_option(value: Any) -> Any:
    return deepcopy(value)


@dataclass(frozen=True)
class ApplicationContribution:
    name: str
    mode: ApplicationMode
    source: Any
    app: App
    path: str = ""
    name_prefix: str = ""
    servers: bool | Mapping[str, Any] = True

    @property
    def mount_path(self) -> str | None:
        """Where the host mounts a preserved application; a merged one is not mounted."""

        return self.path if self.mode == "preserve" else None


def _refuse_preserve_children(name: str, application: Any) -> None:
    """A merged application gives its parts to the root; its own ASGI app is not served."""

    children = [str(child.name) for child in getattr(application, "preserved_applications", ())]
    if children:
        raise ValueError(
            f"Application '{name}' cannot use merge mode: it mounts "
            f"{', '.join(repr(child) for child in children)} in preserve mode, and merge mode "
            f"does not serve the ASGI application of '{name}'. Mount the preserve children on the "
            f"root, or use preserve mode for '{name}'."
        )


def resolve_application_contributions(
    apps: Iterable[Any] | None,
) -> tuple[ApplicationContribution, ...]:
    contributions: dict[str, ApplicationContribution] = {}
    for item in _listed_applications(apps):
        app = _as_app(item)
        source = app.application
        name = str(getattr(source, "name", "") or "").strip()
        if getattr(getattr(source, "factories", None), "has_refreshable", False):
            raise ValueError(
                f"Application '{name}' declares refreshable Factories "
                "and cannot be composed into another application."
            )
        if not _APPLICATION_NAME_PATTERN.fullmatch(name):
            raise ValueError(
                "Application name must start with a lowercase letter and contain only "
                "lowercase letters, numbers, underscores, or hyphens."
            )
        if name in _APPLICATION_REGISTRY_RESERVED_NAMES:
            raise ValueError(f"Application name '{name}' conflicts with application registry API.")
        if name in contributions:
            raise ValueError(f"apps= contains duplicate application name '{name}'.")
        if app.mode == "merge":
            _refuse_preserve_children(name, source)
        contributions[name] = ApplicationContribution(
            name=name,
            mode=app.mode,
            source=source,
            app=app,
            path=f"/apps/{name}" if app.path is None else app.path,
            name_prefix=app.prefix,
            servers=app.mcp,
        )
    resolved = tuple(contributions.values())
    _refuse_overlapping_mounts(resolved)
    return resolved


def _listed_applications(apps: Any) -> tuple[Any, ...]:
    if apps is None:
        return ()
    if (
        isinstance(apps, (str, bytes, Mapping, App))
        or not isinstance(apps, Iterable)
        or getattr(apps, "_is_stackemic_application", False)
    ):
        raise TypeError(
            f"apps= expects a list of applications, got {type(apps).__name__}. "
            "Write apps=[App(...)]."
        )
    return tuple(apps)


def _as_app(item: Any) -> App:
    item = object_from_class(item, option="apps", base=App)
    if not isinstance(item, App):
        if isinstance(item, type) or not getattr(item, "_is_stackemic_application", False):
            shown = item.__name__ if isinstance(item, type) else type(item).__name__
            raise TypeError(f"apps= expects App or Stackemic instances, got {shown}.")
        return App(item)
    if not {"application", "mode", "path", "prefix", "mcp"} <= set(vars(item)):
        raise TypeError(
            f"apps=: {type(item).__name__} does not call super().__init__(application, ...) "
            "in its constructor."
        )
    # A subclass can assign the attributes again, so check the values that the host uses.
    return _checked_copy(item)


def _checked_copy(app: App) -> App:
    path = "/" if app.path == "" else app.path
    checked = App(app.application, mode=app.mode, path=path, prefix=app.prefix, mcp=app.mcp)
    app.path, app.prefix, app.mcp = checked.path, checked.prefix, checked.mcp
    return app


def _refuse_overlapping_mounts(contributions: Sequence[ApplicationContribution]) -> None:
    """A mount answers every path below it, so two mounts never contain each other."""

    mounts = [item for item in contributions if item.mode == "preserve"]
    for index, first in enumerate(mounts):
        for second in mounts[index + 1 :]:
            if is_below(first.path, second.path) or is_below(second.path, first.path):
                raise ValueError(
                    f"Applications '{first.name}' ({first.path}) and '{second.name}' "
                    f"({second.path}) use overlapping paths in preserve mode. Give each one its "
                    "own path: App(..., path=...)."
                )


def is_below(path: str, parent: str) -> bool:
    """Whether a URL path is ``parent`` or below it."""

    return path == parent or path.startswith(f"{parent}/")


# Settings that the root owns in merge mode, with the values that mean "not set". A merged
# application runs on the root's settings, so its own value for one of these has no effect.
# When merge mode stops using another child setting, add it here and to the
# ``root_owned_settings(...)`` call in ``configure_stackemic_instance``: a child setting is
# never dropped without a warning.
_ROOT_OWNED_UNSET: dict[str, tuple[Any, ...]] = {
    "prefix": ("",),
    "max_body_bytes": (1 * 1024 * 1024,),
    "cors": (False, None),
    "debug_errors": (None,),
    "seeds": (None,),
    "seed_on_startup": (False,),
    "seed_profile": ("default",),
    "public_origin": (None,),
    "allowed_hosts": ((),),
    "jobs": (None,),
    "network": (None,),
    "files": (None,),
}
# Root-owned settings that give the merged application a capability: without the same
# capability on the root, the merged application cannot work.
_ROOT_CAPABILITIES = ("jobs", "network")


def root_owned_settings(**values: Any) -> tuple[str, ...]:
    """The names of the root-owned settings that a ``Stackemic(...)`` call sets."""

    unknown = set(values) - set(_ROOT_OWNED_UNSET)
    if unknown:
        raise TypeError(f"not a root-owned setting: {', '.join(sorted(unknown))}")
    return tuple(
        sorted(
            name
            for name, value in values.items()
            if not any(value is unset or value == unset for unset in _ROOT_OWNED_UNSET[name])
            and not (isinstance(value, Mapping) and not value)
        )
    )


def resolve_network_declarations(
    name: str,
    network: Network | None,
    own: NetworkContribution | None,
    contributions: Sequence[ApplicationContribution],
) -> tuple[Network | None, NetworkContribution, JobPolicy, JobPolicy]:
    """Add the declarations of an application and of what it merges to its network.

    Also return what the application passes on to a root that merges it, the job policy that
    its own contribution gives its operations, and the policy of the applications that have none.
    """

    if own is not None and not isinstance(own, NetworkContribution):
        raise NetworkConfigError(
            "Stackemic(..., network_contribution=...) requires a NetworkContribution"
        )
    sources = [(name, own or NetworkContribution())] + [
        (contribution.name, contribution.source.network_contribution)
        for contribution in contributions
        if contribution.mode == "merge"
    ]
    contributed = (
        JobPolicy() if own is None else JobPolicy(admission=own.admission, routing=own.routing)
    )
    root_policy = contributed
    if isinstance(network, Network):
        for field_name in ("admission", "routing"):
            mine, theirs = getattr(contributed, field_name), getattr(network, field_name)
            if mine is not None and theirs is not None and mine is not theirs:
                raise NetworkConfigError(
                    f"Application '{name}' contributes network.{field_name}, which has a "
                    "different value in this network."
                )
        root_policy = JobPolicy(admission=network.admission, routing=network.routing).over(
            contributed
        )
        if network.routing is not None and network.capacity is None:
            raise NetworkConfigError(
                f"Application '{name}' sets network.routing, which requires network.capacity"
            )
        if network.capacity is not None:
            root_policy = root_policy.over(JobPolicy(routing=most_room))
    declared = NetworkContribution()
    for owner, source in sources:
        declared = declared.merged_with(source, owner=owner)
        if isinstance(network, Network):
            network = network.with_contribution(source, owner=owner)
    if isinstance(network, Network):
        for owner, source in sources:
            if source.admission is not None and not network.queues:
                raise NetworkConfigError(
                    f"Application '{owner}' contributes network.admission, which requires "
                    "network.queues"
                )
            if source.routing is not None and network.capacity is None:
                raise NetworkConfigError(
                    f"Application '{owner}' contributes network.routing, which requires "
                    "network.capacity"
                )
    return network, declared, contributed, root_policy


def check_merged_application_settings(
    instance: Any, contributions: Sequence[ApplicationContribution]
) -> None:
    """Refuse a merged application whose capability the root lacks; warn about ignored settings.

    Runs after the root has built its own jobs and network runtimes.
    """

    for contribution in contributions:
        if contribution.mode != "merge":
            continue
        name = contribution.name
        settings = tuple(getattr(contribution.source, "_root_owned_settings", ()) or ())
        for capability in _ROOT_CAPABILITIES:
            if capability in settings and getattr(instance, capability, None) is None:
                raise ValueError(
                    f"Merged application '{name}' configures {capability}=, but the root has "
                    f"no {capability}=. A merged application runs on the root's {capability}: "
                    f"pass {capability}= to the root, or compose '{name}' in preserve mode."
                )
        if (
            not contribution.source.network_contribution.is_empty
            and getattr(instance, "network", None) is None
        ):
            raise ValueError(
                f"Merged application '{name}' contributes network declarations, but the root "
                f"has no network=. Pass network= to the root, or compose '{name}' in "
                "preserve mode."
            )
        if settings:
            warnings.warn(
                f"Merged application '{name}' sets {', '.join(settings)}; in merge mode the "
                "root's settings apply and these have no effect. Set them on the root, or "
                f"compose '{name}' in preserve mode.",
                UserWarning,
                stacklevel=4,
            )


def merge_application_composition(
    composition: ResolvedFactoryComposition,
    contributions: Sequence[ApplicationContribution],
) -> ResolvedFactoryComposition:
    merged = tuple(item for item in contributions if item.mode == "merge")
    if not merged:
        return composition

    stacks = list(composition.stacks)
    plugins = list(composition.plugins)
    factory_manifest = list(composition.factory_manifest)
    artefact_catalog = composition.artefact_catalog
    contexts: dict[str, Any] = {}

    for contribution in merged:
        child_state = getattr(contribution.source, "runtime_state", None)
        child_composition = getattr(child_state, "composition", None)
        if not isinstance(child_composition, ResolvedFactoryComposition):
            raise TypeError(
                f"Application '{contribution.name}' has no resolved Stackemic composition."
            )
        stacks.extend(child_composition.stacks)
        child_scope = PluginScope(
            kind="app",
            id=f"application:{contribution.name}",
            name=contribution.name,
        )
        for entry in child_composition.plugins:
            if (
                isinstance(entry, tuple)
                and len(entry) in (2, 3)
                and isinstance(entry[0], PluginScope)
            ):
                source_scope = entry[0]
                plugin = entry[1]
                source = entry[2] if len(entry) == 3 else "explicit"
                target_scope = child_scope if source_scope.kind == "app" else source_scope
            else:
                plugin = entry
                source = "explicit"
                target_scope = child_scope
            plugins.append(
                (
                    target_scope,
                    _clone_composed_plugin(plugin, contribution.name),
                    str(source or "explicit"),
                )
            )
        contexts[contribution.name] = child_composition.ctx
        factory_manifest.extend(
            {**dict(entry), "application": contribution.name}
            for entry in child_composition.factory_manifest
        )
        artefact_catalog.merge_from(child_composition.artefact_catalog)

    return replace(
        composition,
        stacks=tuple(stacks),
        plugins=tuple(plugins),
        disabled_plugins=composition.disabled_plugins,
        ctx=_compose_application_context(composition.ctx, contexts),
        factory_manifest=tuple(factory_manifest),
        artefact_catalog=artefact_catalog,
    )


def bind_application_registry(
    instance: Any,
    contributions: Sequence[ApplicationContribution],
    stacks: Sequence[type] = (),
    *,
    prefix: str = "",
) -> None:
    handles = {
        contribution.name: ApplicationHandle(
            name=contribution.name,
            mode=contribution.mode,
            source=contribution.source,
            runtime=instance if contribution.mode == "merge" else contribution.source,
            mount_path=contribution.mount_path,
            path=contribution.mount_path or f"{prefix}{contribution.path}",
        )
        for contribution in contributions
    }
    instance.apps = ApplicationRegistry(handles)
    instance._application_contributions = tuple(contributions)
    stack_application_ids: dict[str, str] = {}
    stack_job_policies: dict[str, JobPolicy] = {}
    stack_application_names: dict[type[Any], str] = {}
    published: dict[type[Any], tuple[str, str]] = {}
    for contribution in contributions:
        if contribution.mode != "merge":
            continue
        child_composition = contribution.source.runtime_state.composition
        for stack in child_composition.stacks:
            stack_application_names[stack] = contribution.name
            child_names = contribution.source.public_names
            published[stack] = (
                f"{contribution.name_prefix}{child_names.prefix(stack)}",
                f"{contribution.path}{child_names.path(stack)}",
            )
            scope_id = str(getattr(stack, "_stack_scope_id", "") or "")
            if scope_id:
                stack_application_ids[scope_id] = contribution.name
                # A stack that the child merged keeps the policy of its own application first.
                child = contribution.source
                stack_job_policies[scope_id] = child._stack_job_policies.get(
                    scope_id, JobPolicy()
                ).over(child._contributed_job_policy)
    instance._stack_application_ids = stack_application_ids
    instance._stack_job_policies = stack_job_policies
    instance._stack_application_names = stack_application_names
    instance.public_names = PublicNames(
        (stack, *published.get(stack, ("", ""))) for stack in stacks
    )


def bind_application_manifest(instance: Any) -> None:
    instance.application_manifest = tuple(
        {
            "name": handle.name,
            "mode": handle.mode,
            "mount_path": handle.mount_path,
            "project_key": handle.project_key,
            "source_project_key": handle.source_project_key,
        }
        for handle in getattr(instance, "apps", ApplicationRegistry()).values()
    )


def mount_preserved_applications(instance: Any) -> None:
    contributions = tuple(
        contribution
        for contribution in getattr(instance, "_application_contributions", ())
        if contribution.mode == "preserve"
    )
    if not contributions:
        return
    require_separate_database_files(instance)

    primary_output = instance.outputs[instance.primary_adapter_name]
    target = primary_output.target
    mount = getattr(target, "mount", None)
    router = getattr(target, "router", None)
    parent_lifespan = getattr(router, "lifespan_context", None)
    if not callable(mount) or router is None or not callable(parent_lifespan):
        raise TypeError(
            "App(..., mode='preserve') requires a primary ASGI adapter with mount and lifespan "
            "support."
        )

    existing_paths = {
        str(getattr(route, "path", "") or "").rstrip("/")
        for route in getattr(target, "routes", ())
        if str(getattr(route, "path", "") or "")
    }
    child_lifespans: list[tuple[Any, Any]] = []
    root_project_key = str(getattr(instance.runtime_project_ref, "key", "") or "")

    for contribution in contributions:
        child = contribution.source
        child_target = getattr(child, "app", None)
        child_router = getattr(child_target, "router", None)
        child_lifespan = getattr(child_router, "lifespan_context", None)
        if child_target is None or child_router is None or not callable(child_lifespan):
            raise TypeError(
                f"Preserved application '{contribution.name}' must expose a mountable ASGI app with lifespan support."
            )
        mount_path = str(contribution.mount_path or "").rstrip("/")
        # The host answers its own routes first, so a route below the mount hides a child route.
        hidden = next((path for path in sorted(existing_paths) if is_below(path, mount_path)), None)
        if hidden is not None:
            raise ValueError(
                f"Application mount path '{mount_path}' conflicts with an existing route: "
                f"'{hidden}'. Give '{contribution.name}' another path: App(..., path=...)."
            )
        child_project_key = str(
            getattr(getattr(child, "runtime_project_ref", None), "key", "") or ""
        )
        if child_project_key == root_project_key:
            raise ValueError(
                f"Preserved application '{contribution.name}' must use a project_key distinct from its parent."
            )
        child_lifespans.append((child_target, child_lifespan))
        if instance.public_origin and child.public_origin != instance.public_origin:
            if _publishes_mcp_over_http(child):
                raise ValueError(
                    f"Preserved application '{contribution.name}' publishes MCP over HTTP: give "
                    f"it public_origin='{instance.public_origin}', like the root."
                )
        mount(mount_path, child_target)
        child._preserving_parent = (instance, mount_path)

    @asynccontextmanager
    async def _combined_lifespan(app: Any) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(parent_lifespan(app))
            for child_target, child_lifespan in child_lifespans:
                await stack.enter_async_context(child_lifespan(child_target))
            yield

    router.lifespan_context = _combined_lifespan


def _publishes_mcp_over_http(instance: Any) -> bool:
    return any(
        mount.metadata.get("transport") in {"streamable-http", "sse"}
        for output in getattr(instance, "outputs", {}).values()
        for mount in output.mounts
    )


def application_topology(instance: Any) -> dict[str, dict[str, Any]]:
    records: dict[str, dict[str, Any]] = {}
    for name, handle in getattr(instance, "apps", ApplicationRegistry()).items():
        records[name] = {
            "mode": handle.mode,
            "mount_path": handle.mount_path,
            "project_key": handle.project_key,
            "source_project_key": handle.source_project_key,
            "runtime_status": str(
                getattr(getattr(handle.source, "runtime_state", None), "status", "") or ""
            ),
        }
    return records


def _compose_application_context(host_ctx: Any, contexts: Mapping[str, Any]) -> Any:
    """Add the ``ctx`` of each merged application under ``apps``.

    A mapping of the host stays a mapping. The provider of a child stays under its name, and
    each request renders it.
    """

    apps = {
        name: value if callable(value) else dict(value or {}) for name, value in contexts.items()
    }
    if not callable(host_ctx):
        host = dict(host_ctx or {})
        if "apps" in host:
            raise ValueError(
                "Stackemic ctx uses the reserved 'apps' key when merged apps are configured."
            )
        return {**host, "apps": apps}

    def composed_ctx(**kwargs: Any) -> Mapping[str, Any]:
        rendered = host_ctx(**kwargs)
        if rendered is None:
            rendered = {}
        if not isinstance(rendered, Mapping):
            raise TypeError("Stackemic ctx provider must return a mapping.")
        if "apps" in rendered:
            raise ValueError(
                "Stackemic ctx provider returned the reserved 'apps' key when merged apps are configured."
            )
        return {**rendered, "apps": apps}

    return composed_ctx


def serve_merged_servers(instance: Any) -> None:
    """Serve the MCP servers that the merged applications declare, as each ``App`` selects them."""

    hosts = {
        adapter.interface_name: (adapter, instance.outputs[name])
        for name, adapter in instance.adapters.items()
        if adapter.interface_name == "mcp"
    }
    for contribution in instance._application_contributions:
        if contribution.mode != "merge":
            continue
        source = contribution.source
        outputs = [
            (adapter, source.outputs[name])
            for name, adapter in source.adapters.items()
            if adapter.interface_name == "mcp"
        ]
        declared = tuple(
            name for adapter, output in outputs for name in adapter.server_names(output)
        )
        names = _served_names(contribution, declared)
        if contribution.servers is False:
            continue
        if "mcp" not in hosts:
            _report_unserved_servers(contribution, tuple(names))
            continue
        host_adapter, host_output = hosts["mcp"]
        for _adapter, output in outputs:
            # The host output changes with each server, so read it again.
            host_adapter.serve_merged(
                instance.outputs[host_output.name],
                output,
                application=contribution.name,
                names=names,
            )


def _served_names(
    contribution: ApplicationContribution, declared: tuple[str, ...]
) -> dict[str, str]:
    """The public name of each server that the host serves for a merged application."""

    servers = contribution.servers
    if isinstance(servers, bool):
        return {name: name for name in declared} if servers else {}
    unknown = sorted(set(servers) - set(declared))
    if unknown:
        available = ", ".join(declared) or "none"
        raise ValueError(
            f"App option of application '{contribution.name}': mcp names the server "
            f"'{unknown[0]}', which the application does not declare. Declared: [{available}]."
        )
    selected = {name: servers.get(name, name) for name in declared}
    return {name: str(target) for name, target in selected.items() if target is not False}


def _report_unserved_servers(contribution: ApplicationContribution, names: tuple[str, ...]) -> None:
    if not names:
        return
    message = (
        f"The host does not serve the MCP servers of application '{contribution.name}' "
        f"({', '.join(names)}), because it has no MCP adapter. Add FastMCPAdapter() to "
        "adapters=[...] of the host, or set App(..., mcp=False)."
    )
    if isinstance(contribution.servers, Mapping):
        raise ValueError(message)
    warnings.warn(message, RuntimeWarning, stacklevel=2)


def attach_applications(instance: Any) -> None:
    """Tell each composed application that its host is built."""

    for contribution in instance._application_contributions:
        contribution.app.on_attach(instance)


__all__ = [
    "ApplicationContribution",
    "application_topology",
    "attach_applications",
    "bind_application_manifest",
    "bind_application_registry",
    "check_merged_application_settings",
    "merge_application_composition",
    "mount_preserved_applications",
    "resolve_application_contributions",
    "serve_merged_servers",
    "root_owned_settings",
]
