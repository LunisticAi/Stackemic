from __future__ import annotations

from dataclasses import replace
from os import PathLike
from pathlib import Path
from typing import (
    Any,
    Awaitable,
    Callable,
    Dict,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
    Type,
)

from sqlalchemy.engine import make_url

from stackemic.access import Access
from stackemic.adapters.sdk.registry import resolve_adapter_outputs
from stackemic.core.contracts.class_arguments import object_from_class
from stackemic.core.contracts.config import RouteSpec
from stackemic.core.contracts.interfaces import InterfaceSurfaceDeclaration
from stackemic.core.errors.contracts import ErrorMapper, ErrorMappings
from stackemic.core.errors.mapping import normalize_error_mappings
from stackemic.core.execution.policies.contracts import PolicyPlugin
from stackemic.core.identity.project import validate_project_key
from stackemic.core.models.base import BaseModel
from stackemic.core.stacks.orbit import Orbit, OrbitContext
from stackemic.databases.sqlite import split_sqlite_url
from stackemic.embeddings.identity import EmbeddingIdentity
from stackemic.embeddings.protocol import Embedder
from stackemic.files import Files
from stackemic.files.api import build_files_api
from stackemic.live import LiveBus
from stackemic.mesh import Network, NetworkConfigError, NetworkContribution
from stackemic.mesh.identity import (
    NODE_KEY_FILE,
    ensure_key_dir,
    load_or_create_seed,
    require_cryptography,
)
from stackemic.packaging.distributions import ensure_components_compatible
from stackemic.plugins.sdk import PluginScope, PluginState, PluginUsage
from stackemic.runtime.boot.app.access import (
    resolve_access_declarations,
    validate_access_bindings,
)
from stackemic.runtime.boot.app.applications import (
    attach_applications,
    bind_application_registry,
    check_merged_application_settings,
    merge_application_composition,
    resolve_application_contributions,
    resolve_network_declarations,
    root_owned_settings,
)
from stackemic.runtime.boot.app.assembly import build_config
from stackemic.runtime.boot.app.composition_resolution import resolve_factory_composition
from stackemic.runtime.boot.app.embedding_runtime import (
    configure_embedded_indexes,
    configure_embedding_runtime,
    embedded_outbox_managed,
)
from stackemic.runtime.boot.app.network_scopes import bind_network_scopes
from stackemic.runtime.boot.app.vector_backend import configure_vector_backend_runtime_state
from stackemic.runtime.boot.assemble import finalize_bootstrap_assembly
from stackemic.runtime.boot.bootstrap.options import init_database_and_options
from stackemic.runtime.boot.bootstrap.plugins import init_plugins
from stackemic.runtime.boot.bootstrap.stacks import init_stacks
from stackemic.runtime.boot.bootstrap.state import RuntimeState
from stackemic.runtime.boot.config.options import normalize_route_prefix, validate_runtime_limits
from stackemic.runtime.changes import ChangeDispatcher
from stackemic.runtime.http.normalization import bootstrap_middleware_state
from stackemic.runtime.internal.identity import resolve_runtime_project_root
from stackemic.runtime.jobs import JobRuntime, JobsConfig
from stackemic.runtime.jobs.retention import retention_network_task
from stackemic.runtime.jobs.scheduling import node_schedule_network_task, schedule_network_task
from stackemic.runtime.leases import LeaseClient
from stackemic.runtime.network import NetworkRuntime
from stackemic.runtime.network.replication import build_replication_plan
from stackemic.runtime.network.replication.capture import install_capture
from stackemic.runtime.network_tasks import (
    NetworkTaskRunner,
    plugin_network_task_entry,
    stack_network_task_entries,
)
from stackemic.runtime.plugins.runtime_state import configure_plugin_runtime_state
from stackemic.runtime.plugins.selection import resolve_plugin_selection
from stackemic.runtime.serve.live.factory_refresh import FactoryRefreshService
from stackemic.runtime.services.schema_management import SchemaManagementConfig
from stackemic.runtime.workers.declarations import Workers
from stackemic.transport.public_origin import (
    normalize_allowed_hosts,
    normalize_public_origin,
)
from stackemic.vectors.embedded_sync import install_embedded_outbox
from stackemic.vectors.provider import is_vector_backend_provider


def configure_stackemic_instance(
    instance: Any,
    *,
    project_key: str,
    stacks: Iterable[Type] | None,
    factories: Iterable[Type] | None = None,
    orbits: Iterable[Orbit | type[Orbit]] | None = None,
    apps: Sequence[Any] | None = None,
    ctx: OrbitContext | None,
    database: Any,
    vectors: Any,
    embeddings: Mapping[str, Any] | None,
    embedding_cache: Any,
    prefix: str,
    debug_errors: bool | None,
    cors: Optional[object],
    auth_policy: Optional[Callable[[RouteSpec, Any, Dict[str, Any]], Awaitable[None] | None]],
    validation_policy: Optional[Callable[[RouteSpec, Dict[str, Any], Any, Dict[str, Any]], None]],
    events_policy: Optional[Callable[[str, RouteSpec, Any], None]],
    rate_limit_policy: Optional[
        Callable[[RouteSpec, Any, Dict[str, Any]], Optional[Dict[str, str]]]
    ],
    error_mappings: ErrorMappings | None,
    error_mapper: ErrorMapper | None,
    base_model: Type[BaseModel],
    policy_defaults: Optional[Dict[str, Any]],
    policy_plugins: Optional[List[PolicyPlugin]],
    plugins: Optional[Iterable[Any]],
    disabled_plugins: Optional[Iterable[Any]],
    middlewares: Optional[Iterable[Tuple[Type[Any], Dict[str, Any]]]],
    request_logging: bool | Dict[str, Any],
    max_body_bytes: int,
    seeds: Mapping[Type[BaseModel], Sequence[Mapping[str, Any]]] | None,
    seed_on_startup: bool,
    seed_profile: str,
    mode: str,
    runtime_tools: str | Mapping[str, Mapping[str, object]] | None,
    readiness_timeout_seconds: float,
    request_timeout_seconds: float,
    shutdown_timeout_seconds: float,
    sync_worker_limit: int,
    startup_report: str,
    schema_management: SchemaManagementConfig | Mapping[str, Any] | None,
    jobs: JobsConfig | Mapping[str, Any] | None,
    network: Network | None,
    network_contribution: NetworkContribution | None,
    access: Access | None,
    files: Files | None,
    migrations: str | PathLike[str] | None,
    project_root: str | PathLike[str] | None,
    runtime_origin: str | None,
    public_origin: str | None,
    allowed_hosts: Sequence[str],
    adapters: Sequence[Any] | None,
    interfaces: Sequence[InterfaceSurfaceDeclaration] | None,
) -> None:
    validate_runtime_limits(max_body_bytes=max_body_bytes, base_model=base_model)
    normalized_error_mappings = normalize_error_mappings(error_mappings)
    instance._root_owned_settings = root_owned_settings(
        prefix=prefix,
        max_body_bytes=max_body_bytes,
        cors=cors,
        debug_errors=debug_errors,
        seeds=seeds,
        seed_on_startup=seed_on_startup,
        seed_profile=seed_profile,
        jobs=jobs,
        network=network,
        files=files,
        public_origin=public_origin,
        allowed_hosts=allowed_hosts,
    )
    instance.public_origin = normalize_public_origin(public_origin)
    instance.allowed_hosts = normalize_allowed_hosts(allowed_hosts)
    application_contributions = resolve_application_contributions(apps)
    database = object_from_class(database, option="database")
    plugins = [object_from_class(item, option="plugins") for item in plugins or ()]
    disabled_plugins = [
        object_from_class(item, option="disabled_plugins") for item in disabled_plugins or ()
    ]
    composition = resolve_factory_composition(
        stacks=stacks,
        factories=factories,
        orbits=orbits,
        plugins=plugins,
        ctx=ctx,
    )
    composition = merge_application_composition(composition, application_contributions)
    instance.disabled_plugins = tuple(disabled_plugins) + tuple(
        getattr(composition, "disabled_plugins", ()) or ()
    )
    active_plugins = [
        plugin[1]
        if isinstance(plugin, tuple)
        and len(plugin) in (2, 3)
        and isinstance(plugin[0], PluginScope)
        else plugin
        for plugin in composition.plugins
    ]
    for stack in composition.stacks:
        get_plugins = getattr(stack, "get_plugins", None)
        if callable(get_plugins):
            active_plugins.extend(get_plugins())
    ensure_components_compatible(active_plugins)
    project_key = validate_project_key(project_key)
    instance.name = project_key
    instance.project_key = project_key
    instance.base_model = base_model
    instance.ctx = composition.ctx
    instance.orbits = dict(composition.orbits)
    instance.orbit_manifest = composition.orbit_manifest
    bind_application_registry(
        instance,
        application_contributions,
        composition.stacks,
        prefix=normalize_route_prefix(prefix),
    )
    for contribution in application_contributions:
        if contribution.mode == "merge":
            instance._lifecycle.include_merged(contribution.source._lifecycle)
        else:
            instance._lifecycle.include_preserved(
                contribution.source._lifecycle, app_name=contribution.name
            )
    instance.project_root = resolve_runtime_project_root(
        project_root,
        stacks=composition.stacks,
    )
    instance.migrations_directory = _migrations_directory(migrations, instance.project_root)
    instance.merged_applications = tuple(
        contribution.source
        for contribution in application_contributions
        if contribution.mode == "merge"
    )
    instance.preserved_applications = tuple(
        contribution.source
        for contribution in application_contributions
        if contribution.mode == "preserve"
    )
    child_interface_surfaces = tuple(
        surface
        for contribution in application_contributions
        if contribution.mode == "merge"
        for surface in tuple(getattr(contribution.source, "interface_surfaces", ()) or ())
    )
    instance.interface_surfaces = (*tuple(interfaces or ()), *child_interface_surfaces)
    if any(
        not isinstance(surface, InterfaceSurfaceDeclaration)
        for surface in instance.interface_surfaces
    ):
        raise TypeError("Stackemic.interfaces must contain InterfaceSurfaceDeclaration values.")

    # Phase 1: Database + Options normalization
    state = RuntimeState(composition=composition)
    instance.runtime_state = state
    state = init_database_and_options(
        state,
        instance,
        database=database,
        project_root=instance.project_root,
        configured_project_root=project_root,
        configured_project_key=project_key,
        prefix=prefix,
        cors=cors,
        mode=mode,
        runtime_tools=runtime_tools,
        readiness_timeout_seconds=readiness_timeout_seconds,
        request_timeout_seconds=request_timeout_seconds,
        shutdown_timeout_seconds=shutdown_timeout_seconds,
        sync_worker_limit=sync_worker_limit,
        startup_report=startup_report,
        debug_errors=debug_errors,
        schema_management=schema_management,
    )
    if files is not None and not isinstance(files, Files):
        raise TypeError("Stackemic(..., files=...) requires a Files instance")
    instance.files = build_files_api(instance, files)
    instance.live = LiveBus()
    instance.jobs = _build_job_runtime(instance, jobs)
    instance.access = resolve_access_declarations(instance.name, access, application_contributions)
    (
        network,
        instance.network_contribution,
        instance._contributed_job_policy,
        instance._root_job_policy,
    ) = resolve_network_declarations(
        instance.name, network, network_contribution, application_contributions
    )
    instance.network = _build_network_runtime(instance, network)
    if instance.network is not None:
        instance.files.bind_sync(instance.network.files_sync)
    if instance.jobs is not None and instance.network is not None:
        instance.jobs.bind_network(instance.network)
    if instance.network is not None and instance.network.config.queues and instance.jobs is None:
        raise NetworkConfigError("Network.queues requires jobs=JobsConfig(...)")
    check_merged_application_settings(instance, application_contributions)

    instance.auth = None
    instance.auth_policy = auth_policy
    instance.validation_policy = validation_policy
    instance.events_policy = events_policy
    instance.rate_limit_policy = rate_limit_policy
    instance.error_mappings = normalized_error_mappings
    instance.error_mapper = error_mapper
    instance.telemetry = None

    instance.runtime_origin = runtime_origin
    instance.seed_on_startup = bool(seed_on_startup)
    instance.seed_profile = str(seed_profile)
    instance.runtime_project_ref = None
    instance._plugin_manager = None
    instance._plugin_model_contributions = {}
    instance.middlewares = []

    # Phase 2: Adapters
    resolved_adapters = resolve_adapter_outputs(adapters)
    state.adapter_resolution = resolved_adapters
    instance.adapters = dict(resolved_adapters.adapters)
    instance.primary_adapter_name = resolved_adapters.primary_adapter_name
    normalized_embeddings = _normalize_embeddings(embeddings)
    if vectors is not None:
        if not is_vector_backend_provider(vectors):
            raise TypeError("Stackemic(..., vectors=...) requires a vector backend provider")
        ensure_components_compatible([vectors])
    instance.vector_backend_provider = vectors
    instance.embeddings = normalized_embeddings
    instance.embedding_cache = embedding_cache

    app_scope = PluginScope(kind="app", id="app", name="app")
    direct_plugins = [
        entry
        for entry in composition.plugins
        if not (isinstance(entry, tuple) and entry and isinstance(entry[0], PluginScope))
    ]
    instance.declared_plugins = tuple(direct_plugins)
    scoped_composed_plugins = [
        entry
        for entry in composition.plugins
        if isinstance(entry, tuple) and entry and isinstance(entry[0], PluginScope)
    ]
    selection = resolve_plugin_selection(
        explicit=direct_plugins,
        disabled=instance.disabled_plugins,
        scope=app_scope,
    )
    disabled_names = {
        str(getattr(plugin, "name", "") or "").strip()
        for plugin in tuple(instance.disabled_plugins or ())
        if str(getattr(plugin, "name", "") or "").strip()
    }
    scoped_plugin_states: list[PluginState] = []
    scoped_plugin_usages = list(selection.usages)
    filtered_scoped_plugins: list[Any] = []
    for entry in scoped_composed_plugins:
        if not (
            isinstance(entry, tuple) and len(entry) in (2, 3) and isinstance(entry[0], PluginScope)
        ):
            filtered_scoped_plugins.append(entry)
            continue
        scope = entry[0]
        plugin = entry[1]
        source = str((entry[2] if len(entry) == 3 else "explicit") or "explicit")
        identity = str(getattr(plugin, "name", "") or "").strip()
        if identity in disabled_names:
            scoped_plugin_states.append(
                PluginState(
                    identity=identity,
                    scope=scope,
                    status="disabled",
                    source="disabled",
                    plugin=plugin,
                    reason=(
                        "inherited app disable wins over explicit customization"
                        if source == "explicit"
                        else "inherited app disable"
                    ),
                )
            )
            if source == "explicit":
                scoped_plugin_usages.append(
                    PluginUsage(
                        plugin=identity,
                        kind="inactive-customization",
                        scope=scope.id,
                        source_location=(f"{type(plugin).__module__}:{type(plugin).__qualname__}"),
                        owner=type(plugin).__qualname__,
                    )
                )
            continue
        filtered_scoped_plugins.append(entry)
        if source == "explicit":
            plugin_type = type(plugin)
            scoped_plugin_usages.append(
                PluginUsage(
                    plugin=identity,
                    kind="plugin-selection",
                    scope=scope.id,
                    source_location=f"{plugin_type.__module__}:{plugin_type.__qualname__}",
                    owner=plugin_type.__qualname__,
                    details={"source": "explicit"},
                )
            )

    for contribution in application_contributions:
        if contribution.mode != "merge":
            continue
        child_scope = PluginScope(
            kind="app",
            id=f"application:{contribution.name}",
            name=contribution.name,
        )
        child_states = tuple(getattr(contribution.source, "plugin_states", ()) or ())
        for child_state in child_states:
            if child_state.scope.kind != "app":
                continue
            rebased = replace(child_state, scope=child_scope)
            if child_state.identity in disabled_names:
                inherited_reason = (
                    "inherited app disable wins over explicit customization"
                    if child_state.source == "explicit"
                    else "inherited app disable"
                )
                rebased = replace(
                    rebased,
                    status="disabled",
                    source="disabled",
                    reason=inherited_reason,
                )
            if not any(
                existing.scope.id == rebased.scope.id and existing.identity == rebased.identity
                for existing in scoped_plugin_states
            ):
                scoped_plugin_states.append(rebased)
        for usage in tuple(getattr(contribution.source, "_plugin_selection_usages", ()) or ()):
            scoped_plugin_usages.append(replace(usage, scope=child_scope.id))

    state.plugin_states = tuple(selection.states) + tuple(scoped_plugin_states)
    instance.plugin_states = state.plugin_states
    instance._plugin_selection_usages = tuple(scoped_plugin_usages)
    composition = replace(
        composition,
        plugins=tuple(selection.entries) + tuple(filtered_scoped_plugins),
    )
    state.composition = composition

    # Phase 3: Plugins
    state = init_plugins(
        state,
        instance,
        plugins=composition.plugins,
        policy_defaults=policy_defaults,
    )

    # Phase 4: Stacks
    state = init_stacks(
        state,
        instance,
        stacks=composition.stacks,
        factory_manifest=composition.factory_manifest,
        artefact_catalog=composition.artefact_catalog,
        allow_empty=bool(application_contributions),
    )

    # Phase 5: Plugin Runtime State
    configure_plugin_runtime_state(
        instance,
        resolved_plugins=state.resolved_plugins,
        scoped_runtime_plugins=state.scoped_runtime_plugins,
        policy_plugins=policy_plugins,
        request_logging=request_logging,
        max_body_bytes=max_body_bytes,
    )
    instance.config = build_config(instance)
    instance.workers = Workers(instance)
    instance.factories = FactoryRefreshService(
        instance, composition.refreshable, composition.factories
    )
    instance.factories.initialize()
    bind_network_scopes(instance)
    configure_embedding_runtime(instance)
    configure_vector_backend_runtime_state(instance)
    configure_embedded_indexes(instance)
    if instance.network is not None:
        instance.network.wrap_vector_backend()
    instance._change_dispatcher = ChangeDispatcher(
        instance._plugin_manager.change_hooks(), instance.live
    )
    instance._change_dispatcher.install(instance.database_runtime.session_local)
    if instance.embedded_indexes:
        install_embedded_outbox(
            instance.database_runtime.session_local, instance, embedded_outbox_managed(instance)
        )
    if instance.network is not None:
        instance.network.replication_plan = build_replication_plan(instance)
        install_capture(
            session_local=instance.database_runtime.session_local,
            engine=instance.database_runtime.engine,
            plan=instance.network.replication_plan,
            node_id=instance.network.node_id,
            node_seed=instance.network.node_seed,
            max_message_bytes=instance.network.config.max_message_bytes,
            on_commit=instance.network.replication.notifier.poke,
        )
        instance.network.install_queued_listener(instance.database_runtime.session_local)
    instance.leases = LeaseClient(instance)
    framework_network_tasks = (
        (
            schedule_network_task(instance.jobs),
            node_schedule_network_task(instance.jobs),
            retention_network_task(instance.jobs),
        )
        if instance.jobs is not None
        else ()
    )
    instance.network_tasks = NetworkTaskRunner(
        instance,
        (
            *(
                plugin_network_task_entry(instance, item)
                for item in (
                    *instance._plugin_manager.network_tasks(),
                    *filter(None, framework_network_tasks),
                )
            ),
            *stack_network_task_entries(instance),
        ),
    )
    validate_access_bindings(instance)

    # Phase 6: Middleware
    bootstrap_middleware_state(
        instance,
        middlewares=middlewares,
    )

    # Phase 7: Assembly (identity, seeds, schema, config, adapters, app)
    finalize_bootstrap_assembly(
        instance,
        state,
        seeds=seeds,
        seed_profile=seed_profile,
        seed_on_startup=seed_on_startup,
    )
    attach_applications(instance)


def _migrations_directory(value: str | PathLike[str] | None, project_root: Path) -> Path | None:
    if value is None:
        return None
    directory = Path(value).expanduser()
    return directory if directory.is_absolute() else Path(project_root) / directory


def _build_job_runtime(
    instance: Any,
    value: JobsConfig | Mapping[str, Any] | None,
) -> JobRuntime | None:
    if value is None:
        return None
    config = value if isinstance(value, JobsConfig) else JobsConfig(**dict(value))
    parsed = make_url(str(instance.database_url))
    if parsed.get_backend_name() != "sqlite" or parsed.database in (None, "", ":memory:"):
        raise ValueError("Durable jobs require a file-backed SQLite database.")
    return JobRuntime(instance, config)


def _build_network_runtime(instance: Any, value: Network | None) -> NetworkRuntime | None:
    if value is None:
        return None
    if not isinstance(value, Network):
        raise NetworkConfigError("Stackemic(..., network=...) requires a Network instance")
    parsed = make_url(str(instance.database_url))
    if parsed.get_backend_name() != "sqlite" or parsed.database in (None, "", ":memory:"):
        raise NetworkConfigError("The node network requires a file-backed SQLite database.")
    # The state directories sit next to the file the driver opens, which is named by the
    # database text as written, not by its percent-decoded form.
    database, _ = split_sqlite_url(str(instance.database_url))
    require_cryptography()
    ensure_components_compatible([value.transport])
    key_dir = Path(value.key_dir) if value.key_dir is not None else Path(f"{database}.network")
    blob_dir = Path(value.blob_dir) if value.blob_dir is not None else Path(f"{database}.blobs")
    ensure_key_dir(key_dir)
    node_seed = load_or_create_seed(key_dir / NODE_KEY_FILE)
    return NetworkRuntime(instance, value, key_dir=key_dir, blob_dir=blob_dir, node_seed=node_seed)


def _normalize_embeddings(embeddings: Mapping[str, Any] | None) -> dict[str, Any]:
    if embeddings is None:
        return {}
    if not isinstance(embeddings, Mapping):
        raise TypeError("Stackemic(..., embeddings=...) requires a mapping")
    normalized: dict[str, Any] = {}
    for name, provider in embeddings.items():
        if not isinstance(name, str) or not name.strip() or name != name.strip():
            raise TypeError("Embedding registry names must be non-empty, trimmed strings")
        if not isinstance(provider, Embedder) or not isinstance(
            provider.identity, EmbeddingIdentity
        ):
            raise TypeError(
                f"Embedding registry entry {name!r} must implement stackemic.embeddings.Embedder"
            )
        normalized[name] = provider
    return normalized
