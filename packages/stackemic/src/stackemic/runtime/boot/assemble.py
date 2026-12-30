from __future__ import annotations

from typing import Any

import anyio

from stackemic.core.schema import collect_persisted_models
from stackemic.runtime.boot.app.adapter_outputs import (
    attach_adapter_runtime_exports,
    build_adapter_outputs,
)
from stackemic.runtime.boot.app.applications import (
    bind_application_manifest,
    mount_preserved_applications,
    serve_merged_servers,
)
from stackemic.runtime.boot.app.assembly import resolve_graph_interfaces
from stackemic.runtime.boot.bootstrap.state import RuntimeState
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed
from stackemic.runtime.boot.seed_wiring import wire_runtime_seeds
from stackemic.runtime.codegen.catalog.runtime_project import build_runtime_project_ref
from stackemic.runtime.internal.devtools import initialize_runtime_tools
from stackemic.runtime.serve.startup_report import serve_when_ready
from stackemic.workers import current_worker


def finalize_bootstrap_assembly(
    instance: Any,
    state: RuntimeState,
    *,
    seeds: Any,
    seed_profile: str,
    seed_on_startup: bool,
) -> None:
    instance.runtime_project_ref = build_runtime_project_ref(
        project_key=instance.project_key,
        project_root=instance.project_root,
    )
    state.runtime_project_ref = instance.runtime_project_ref
    bind_application_manifest(instance)

    persisted_models = collect_persisted_models(instance._stacks)
    state.persisted_models = tuple(persisted_models)
    wire_runtime_seeds(
        instance,
        seeds=seeds,
        persisted_models=persisted_models,
        seed_profile=seed_profile,
        seed_on_startup=seed_on_startup,
    )

    _, instance.interface_routes, instance.interface_surfaces_resolved = resolve_graph_interfaces(
        instance, instance.config
    )
    state.config = instance.config
    instance.outputs = build_adapter_outputs(instance)
    state.outputs = instance.outputs
    instance.adapter_contexts = {name: output.context for name, output in instance.outputs.items()}
    state.adapter_contexts = instance.adapter_contexts
    attach_adapter_runtime_exports(instance, instance.outputs)
    serve_merged_servers(instance)
    mount_preserved_applications(instance)
    instance.app = instance.outputs[instance.primary_adapter_name].target
    serve_when_ready(instance)
    instance.routes = getattr(instance.app, "routes", [])

    state.status = "assembled"


def _initialize_runtime_io(instance: Any) -> None:
    worker = current_worker()
    if worker is not None and worker.kind == "pool":
        # The main process changed the schema and seeded it before it started the pool.
        return
    instance.runtime_state.model_differences = initialize_managed_schema_if_needed(instance)
    if instance.seed_on_startup:
        instance.apply_seeds(profile=instance.seed_profile)
    if instance.runtime_tools.devtools:
        initialize_runtime_tools(instance)


async def initialize_runtime_on_startup(instance: Any) -> None:
    state: RuntimeState = instance.runtime_state
    if state.startup_io_complete:
        return
    await anyio.to_thread.run_sync(lambda: _initialize_runtime_io(instance))
    state.startup_io_complete = True


__all__ = ["finalize_bootstrap_assembly", "initialize_runtime_on_startup"]
