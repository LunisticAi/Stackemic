"""Resolution of the network scope of every application item, once, on the application graph."""

from __future__ import annotations

from typing import Any, Literal

from stackemic.core.contracts.config import (
    ConfigGraph,
    FileScopeSpec,
    NetworkScopeSpec,
    NetworkSpec,
    PluginTableScopeSpec,
)
from stackemic.core.models.decorators import trusted_endpoint_original
from stackemic.core.schema.model_graph import collect_persisted_models
from stackemic.mesh.config import endpoint_label
from stackemic.mesh.errors import NetworkConfigError
from stackemic.mesh.scope import LOCAL, resolve


def _spec(value: tuple[str, str]) -> NetworkScopeSpec:
    return NetworkScopeSpec(value=value[0], source=value[1])


def bind_network_scopes(instance: Any) -> None:
    """Write every resolved scope on ``instance.config``. It is the only writer of scopes."""

    graph: ConfigGraph = instance.config
    runtime = instance.network
    networked = runtime is not None
    mode = runtime.config.scope if networked else LOCAL
    model_overrides, job_overrides, network_task_overrides = _overrides(
        graph, runtime.config.scopes if networked else {}
    )
    if networked:
        persisted = {
            f"{model.__module__}.{model.__qualname__}"
            for model in collect_persisted_models(tuple(getattr(instance, "_stacks", ()) or ()))
        }
        for model in graph.models.values():
            kind: Literal["table", "vector_index"] = "vector_index" if model.vector else "table"
            model.network = _spec(
                resolve(
                    kind=kind,
                    declared=model.declared_network,
                    override=model_overrides.get(model.qualified_name),
                    # The mode shares stored rows, and a model without a table stores none.
                    mode=mode if model.vector or model.qualified_name in persisted else LOCAL,
                    networked=True,
                )
            )
            if kind == "vector_index" and model.network.value == "owner":
                raise NetworkConfigError(
                    f"vector index {model.qualified_name} cannot use the owner scope"
                )
        for job in graph.jobs.values():
            job.queue = _spec(
                resolve(
                    kind="job",
                    declared=job.declared_queue,
                    override=job_overrides.get(job.id),
                    mode=mode,
                    networked=True,
                )
            )
        for item in graph.network_tasks.values():
            item.scope = _spec(
                resolve(
                    kind="network_task",
                    declared=item.declared_scope,
                    override=network_task_overrides.get(item.id),
                    mode=mode,
                    networked=True,
                )
            )
        graph.set_network(
            NetworkSpec(
                mode=mode,
                files=_file_scopes(instance, mode),
                plugin_tables=_plugin_table_scopes(instance, mode),
            )
        )
    instance.files.bind_scopes(graph.network)
    graph.refresh_hash()


def _overrides(
    graph: ConfigGraph, scopes: Any
) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    models: dict[str, str] = {}
    jobs: dict[str, str] = {}
    network_tasks: dict[str, str] = {}
    qualified = {spec.qualified_name for spec in graph.models.values()}
    handlers = {graph.get_job_handler(job.id): job.id for job in graph.jobs.values()}
    network_task_handlers = {
        graph.get_network_task_handler(item.id): item.id for item in graph.network_tasks.values()
    }
    for key, value in scopes.items():
        if isinstance(key, type):
            name = f"{key.__module__}.{key.__qualname__}"
            if name in qualified:
                models[name] = value
                continue
        else:
            original = trusted_endpoint_original(key)
            job_id = handlers.get(original)
            if job_id is not None:
                jobs[job_id] = value
                continue
            network_task_id = network_task_handlers.get(original)
            if network_task_id is not None:
                network_tasks[network_task_id] = value
                continue
        raise NetworkConfigError(
            f"network.scopes key {endpoint_label(key)} is not a mounted model, @job, or @network operation"
        )
    return models, jobs, network_tasks


def _file_scopes(instance: Any, mode: str) -> tuple[FileScopeSpec, ...]:
    entries: list[FileScopeSpec] = []
    for key, value in instance.files.config.network.items():
        location, _, folder = key.partition("/")
        entries.append(
            FileScopeSpec(location, folder, NetworkScopeSpec(value=value, source="declared"))
        )
    declared_whole = {entry.location for entry in entries if entry.folder == ""}
    if mode == "network":
        for location in ("data", "roaming"):
            if location not in declared_whole:
                scope = _spec(
                    resolve(kind="file", declared=None, override=None, mode=mode, networked=True)
                )
                entries.append(FileScopeSpec(location, "", scope))
    return tuple(sorted(entries, key=lambda entry: (entry.location, entry.folder)))


def _plugin_table_scopes(instance: Any, mode: str) -> tuple[PluginTableScopeSpec, ...]:
    manager = getattr(instance, "_plugin_manager", None)
    if manager is None:
        return ()
    return tuple(
        PluginTableScopeSpec(
            # SQLAlchemy names are a ``str`` subclass, which strict JSON outputs refuse.
            str(item.table.name),
            _spec(
                resolve(
                    kind="plugin_table",
                    declared=item.network,
                    override=None,
                    mode=mode,
                    networked=True,
                )
            ),
        )
        for item in manager.plugin_tables()
    )


def model_scope(graph: ConfigGraph, model: type) -> str:
    """The resolved scope of a model class: local without a network or without a record."""

    name = f"{model.__module__}.{model.__qualname__}"
    for spec in graph.models.values():
        if spec.qualified_name == name:
            return spec.network.value if spec.network is not None else LOCAL
    return LOCAL


__all__ = ["bind_network_scopes", "model_scope"]
