from __future__ import annotations

from dataclasses import replace
from typing import Any, cast

from stackemic.adapters.sdk import (
    AdapterContext,
    RuntimeBindings,
)
from stackemic.adapters.sdk.declarations import (
    ResolvedInterfaceRoute,
    ResolvedInterfaceSurface,
    reject_retired_interface_declarations,
    resolve_interface_routes,
    resolve_interface_surfaces,
)
from stackemic.adapters.sdk.vector_metadata import extract_vector_metadata
from stackemic.core.contracts.config import ConfigGraph
from stackemic.runtime.internal.adapter_surfaces import RuntimeInternalSurfaceService
from stackemic.runtime.serve.execution.executor import RouteExecutor
from stackemic.runtime.serve.execution.websocket import WebSocketRouteExecutor

from .bindings import build_runtime_bindings, resolve_runtime_backend
from .lifespan import build_lifespan_context


def build_config(instance: Any) -> ConfigGraph:
    merged = ConfigGraph(defer_hash=True)

    for stack_cls in instance._stacks:
        config_cls = getattr(stack_cls, "_latest_subclass", None) or stack_cls
        application_id = instance._stack_application_names.get(stack_cls)
        config = config_cls.get_config(
            prefix=f"{instance.prefix}{instance.public_names.path(stack_cls)}",
            name_prefix=instance.public_names.prefix(stack_cls),
        )

        for model_spec in config.models.values():
            model_spec.application_id = application_id
            merged.add_model(model_spec)
        for route_spec in config.routes:
            route_spec.application_id = application_id
            merged.add_route(route_spec)
        for stack_spec in config.stacks.values():
            merged.add_stack(stack_spec)
        for job_spec in config.iter_jobs():
            merged.add_job(job_spec, config.get_job_handler(job_spec.id))
        for network_task_spec in config.iter_network_tasks():
            merged.add_network_task(
                network_task_spec, config.get_network_task_handler(network_task_spec.id)
            )

    merged.set_interface_surfaces(tuple(getattr(instance, "interface_surfaces", ()) or ()))
    merged.refresh_hash()
    return merged


def resolve_graph_interfaces(
    instance: Any, graph: ConfigGraph
) -> tuple[
    tuple[Any, ...],
    dict[str, tuple[ResolvedInterfaceRoute, ...]],
    dict[str, tuple[ResolvedInterfaceSurface, ...]],
]:
    """Resolve and validate the authored interfaces of ``graph`` against the adapters."""
    routes = tuple(graph.iter_routes())
    interface_routes = resolve_interface_routes(routes)
    interface_surfaces = resolve_interface_surfaces(graph.interface_surfaces, routes)
    reject_retired_interface_declarations(interface_routes, interface_surfaces)
    available_interfaces = {
        str(getattr(adapter, "interface_name", "") or "") for adapter in instance.adapters.values()
    }
    missing_interfaces = sorted(set(graph.required_interfaces()) - available_interfaces)
    if missing_interfaces:
        raise ValueError(
            f"Authored interface '{missing_interfaces[0]}' requires its adapter in "
            "Stackemic(..., adapters=[...])."
        )
    return routes, dict(interface_routes), dict(interface_surfaces)


def build_runtime_executor(instance: Any, bindings: RuntimeBindings) -> RouteExecutor:
    owner_bindings = {
        contribution.name: build_runtime_bindings(
            contribution.source,
            runtime_owner=instance,
            mandatory_owner=instance,
            application_id=contribution.name,
        )
        for contribution in tuple(getattr(instance, "_application_contributions", ()) or ())
        if contribution.mode == "merge"
    }
    if bindings.response_preparer is not None:
        owner_bindings = {
            name: replace(owner, response_preparer=bindings.response_preparer)
            for name, owner in owner_bindings.items()
        }
    return RouteExecutor(
        instance.config,
        bindings,
        default_max_body_bytes=instance.max_body_bytes,
        debug_errors=instance.debug_errors,
        app_ref=instance,
        owner_bindings=owner_bindings,
    )


def build_adapter_context(
    instance: Any,
    adapter: Any,
    output_name: str,
    is_primary: bool,
    bindings: RuntimeBindings | None = None,
    executor: RouteExecutor | None = None,
) -> AdapterContext:
    resolved_bindings = bindings or build_runtime_bindings(instance)
    resolved_executor = executor or build_runtime_executor(instance, resolved_bindings)
    adapter_extensions: dict[str, tuple[Any, ...]] = cast(
        dict[str, tuple[Any, ...]],
        getattr(
            getattr(instance, "_plugin_manager", None),
            "adapter_extensions",
            lambda: {},
        )()
        or {},
    )
    return AdapterContext(
        app_name=instance.name,
        adapter_name=adapter.name,
        output_name=output_name,
        is_primary=is_primary,
        config=instance.config,
        routes=tuple(instance.config.iter_routes()),
        bindings=resolved_bindings,
        executor=resolved_executor,
        debug_errors=instance.debug_errors,
        default_max_body_bytes=instance.max_body_bytes,
        runtime_tools=instance.runtime_tools,
        runtime_project_ref=instance.runtime_project_ref,
        internal_surfaces=RuntimeInternalSurfaceService(instance),
        runtime_origin=getattr(instance, "runtime_origin", None),
        mode=instance.mode,
        adapter_extensions=dict(adapter_extensions),
        interface_routes=dict(getattr(instance, "interface_routes", {}) or {}),
        interface_surfaces=dict(getattr(instance, "interface_surfaces_resolved", {}) or {}),
        lifespan=build_lifespan_context(instance) if is_primary else None,
        vectors=extract_vector_metadata(
            instance.config,
            backend=getattr(instance, "vector_backend", None),
            backend_configs=getattr(instance, "vector_backend_configs", None),
            embeddings=getattr(instance, "embedding_runtime", None),
        ),
        runtime_status=lambda: instance.runtime_state.status,
        websocket_executor=WebSocketRouteExecutor(
            instance.config,
            resolved_bindings,
            app_ref=instance,
            route_executor=resolved_executor,
            runtime_status=lambda: instance.runtime_state.status,
        ),
        factories=(
            instance.factories.routes() if getattr(instance, "factories", None) is not None else ()
        ),
    )


def bind_runtime_state(instance: Any, app: Any) -> None:
    app_state = getattr(app, "state", None)
    if app_state is None:
        raise TypeError(
            "Stackemic runtime requires application.state for runtime context bindings."
        )
    app_state.stackemic_instance = instance
    app_state.stackemic_app_name = instance.name
    app_state.stackemic_mode = instance.mode
    app_state.runtime_tools = instance.runtime_tools


__all__ = [
    "bind_runtime_state",
    "build_adapter_context",
    "build_config",
    "build_lifespan_context",
    "build_runtime_bindings",
    "build_runtime_executor",
    "resolve_runtime_backend",
]
