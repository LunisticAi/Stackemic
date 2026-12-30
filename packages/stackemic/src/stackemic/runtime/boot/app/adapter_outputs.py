from __future__ import annotations

from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import replace
from typing import Any, AsyncIterator, cast

from stackemic.adapters.sdk import (
    AdapterBuildResult,
    AdapterDocumentationContribution,
    AdapterMount,
    AdapterOutput,
    AdapterOutputKind,
    AdapterRuntimeMount,
    bind_application_lifespan,
    validate_adapter_projection,
)
from stackemic.adapters.sdk.mounts import mount_application
from stackemic.runtime.boot.app.assembly import (
    bind_runtime_state,
    build_adapter_context,
    build_runtime_bindings,
    build_runtime_executor,
)
from stackemic.runtime.http.middleware import (
    apply_exception_handlers,
    apply_middlewares,
)
from stackemic.runtime.serve.execution.managed import ManagedExecutionService
from stackemic.transport.cors import apply_cors
from stackemic.transport.host_guard import HostGuardMiddleware
from stackemic.transport.well_known import WellKnownMiddleware


def build_adapter_outputs(instance: Any) -> dict[str, AdapterOutput]:
    outputs: dict[str, AdapterOutput] = {}
    primary_output_name = getattr(instance, "primary_adapter_name", "")
    primary_adapter = dict(getattr(instance, "adapters", {})).get(primary_output_name)
    response_preparer = primary_adapter.prepare_response if primary_adapter is not None else None
    bindings = build_runtime_bindings(instance)
    if response_preparer is not None:
        bindings = replace(bindings, response_preparer=response_preparer)
    executor = build_runtime_executor(instance, bindings)
    instance._executor = executor
    instance._managed_execution = ManagedExecutionService(instance, executor)
    instance._plugin_manager.bind_private_method_capabilities(
        instance,
        instance._managed_execution,
    )
    pending_mounts: list[tuple[str, str, Any]] = []
    pending_mount_lifespans: list[tuple[Any, Any]] = []
    lifespan_app_ids: set[int] = set()
    primary_target: Any | None = None

    def _queue_lifespan(app: Any) -> None:
        app_id = id(getattr(app, "lifespan_owner", app))
        if app_id in lifespan_app_ids:
            return
        lifespan = getattr(app, "lifespan", None)
        if callable(lifespan):
            lifespan_app_ids.add(app_id)
            pending_mount_lifespans.append((app, lifespan))

    instance._adapter_mount_lifespans = pending_mount_lifespans
    instance._adapter_mount_lifespan_ids = lifespan_app_ids
    instance._adapter_dynamic_mount_paths = set()
    instance._own_host_policy_paths = set()

    for output_name, adapter in dict(getattr(instance, "adapters", {})).items():
        is_primary = output_name == primary_output_name
        output_kind = cast(AdapterOutputKind, getattr(adapter, "output_kind", None))
        if is_primary and output_kind != "asgi":
            raise TypeError("The primary adapter output must be ASGI-callable.")
        if not is_primary and output_kind == "asgi":
            raise TypeError(
                "Only one ASGI adapter output is supported; use one primary ASGI output plus non-ASGI secondary outputs."
            )

        context = build_adapter_context(
            instance,
            adapter=adapter,
            output_name=output_name,
            is_primary=is_primary,
            bindings=bindings,
            executor=executor,
        )
        result = adapter.build(context)
        if not isinstance(result, AdapterBuildResult):
            raise TypeError(f"Adapter '{output_name}' build(ctx) must return AdapterBuildResult.")
        projection = validate_adapter_projection(result.projection)
        if not isinstance(result.documentation, AdapterDocumentationContribution):
            raise TypeError(
                f"Adapter '{output_name}' documentation must be an AdapterDocumentationContribution."
            )
        target = result.target
        if is_primary:
            primary_target = target
            instance._primary_adapter_target = target
            bind_application_lifespan(instance, target, context.lifespan)
            bind_runtime_state(instance, target)
            if hasattr(target, "add_middleware"):
                apply_cors(instance, target)
                apply_middlewares(instance, target)
                target.add_middleware(WellKnownMiddleware, instance=instance)
                # Added last, so it is the outermost middleware.
                target.add_middleware(HostGuardMiddleware, instance=instance)
            if hasattr(target, "add_exception_handler"):
                apply_exception_handlers(instance, target)

        mounts = tuple(result.mounts)
        for mount in mounts:
            if not isinstance(mount, AdapterMount):
                raise TypeError(
                    f"Adapter '{output_name}' returned a mount that is not AdapterMount."
                )
        runtime_mounts = tuple(result.runtime_mounts)
        for runtime_mount in runtime_mounts:
            if not isinstance(runtime_mount, AdapterRuntimeMount):
                raise TypeError(
                    f"Adapter '{output_name}' returned a runtime mount that is not "
                    "AdapterRuntimeMount."
                )
            path = str(runtime_mount.path or "").strip()
            if not path.startswith("/_stackemic/runtime/"):
                raise ValueError(
                    f"Adapter '{output_name}' runtime mount must be under '/_stackemic/runtime/'."
                )
            if runtime_mount.app is None:
                raise TypeError(f"Adapter '{output_name}' runtime mount '{path}' has no ASGI app.")
            _queue_lifespan(runtime_mount.app)
        metadata = dict(result.metadata)
        runtime_exports = dict(result.runtime_exports)
        for mount in mounts:
            path = str(mount.path or "").strip()
            app = mount.app
            if path and mount.metadata.get("own_host_policy") is True:
                instance._own_host_policy_paths.add(path.rstrip("/"))
            if path and app is not None:
                pending_mounts.append((output_name, path, app))
                _queue_lifespan(app)
        outputs[output_name] = AdapterOutput(
            name=output_name,
            adapter_name=adapter.name,
            kind=output_kind,
            documentation=result.documentation,
            target=target,
            context=context,
            is_primary=is_primary,
            client_surfaces=result.client_surfaces,
            mounts=mounts,
            runtime_mounts=runtime_mounts,
            runtime_exports=runtime_exports,
            metadata=metadata,
            surfaces=result.surfaces,
            projection=projection,
        )
    if primary_target is not None and hasattr(primary_target, "mount"):
        if pending_mount_lifespans or getattr(primary_target, "router", None) is not None:
            router = getattr(primary_target, "router", None)
            parent_lifespan = (
                getattr(router, "lifespan_context", None) if router is not None else None
            )

            @asynccontextmanager
            async def _combined_lifespan(app: Any) -> AsyncIterator[None]:
                async with AsyncExitStack() as stack:
                    if callable(parent_lifespan):
                        await stack.enter_async_context(parent_lifespan(app))
                    for mount_app, lifespan in pending_mount_lifespans:
                        await stack.enter_async_context(lifespan(mount_app))
                    yield

            if router is not None:
                router.lifespan_context = _combined_lifespan
        for _output_name, path, app in sorted(
            pending_mounts, key=lambda item: len(item[1]), reverse=True
        ):
            mount_application(primary_target, path, app)
    return outputs


def attach_adapter_runtime_exports(instance: Any, outputs: dict[str, AdapterOutput]) -> None:
    reserved = {
        "adapter_contexts",
        "adapters",
        "app",
        "apps",
        "config",
        "factories",
        "outputs",
        "primary_adapter_name",
        "routes",
    }
    for output_name, output in outputs.items():
        for raw_name, value in dict(output.runtime_exports).items():
            name = str(raw_name).strip()
            if not name.isidentifier() or name.startswith("_"):
                raise TypeError(
                    f"Adapter '{output_name}' runtime export name must be a public Python identifier."
                )
            if (
                name in reserved
                or hasattr(type(instance), name)
                or name in getattr(instance, "__dict__", {})
            ):
                raise TypeError(
                    f"Adapter '{output_name}' runtime export '{name}' conflicts with Stackemic runtime state."
                )
            setattr(instance, name, value)
