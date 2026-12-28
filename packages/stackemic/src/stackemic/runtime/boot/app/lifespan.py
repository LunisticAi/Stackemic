from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any, AsyncIterator, Callable

from stackemic.runtime.internal.devtools import (
    register_runtime_instance,
    schedule_runtime_registration_retry,
)
from stackemic.runtime.internal.installed_runtime import (
    add_started_application,
    installed_runtime_origin,
)
from stackemic.workers import current_worker


def build_lifespan_context(instance: Any) -> Callable[..., Any]:
    needs_runtime_registration = bool(instance.runtime_tools.devtools)
    has_plugin_lifespan_hooks = (
        bool(instance.plugins) and instance._plugin_manager.has_lifespan_hooks()
    )

    @asynccontextmanager
    async def _lifespan(app: Any) -> AsyncIterator[None]:
        from stackemic.adapters.sdk import application_lifespan_for
        from stackemic.runtime.application_service.client_surface_exports import (
            ensure_client_surface_exports,
        )
        from stackemic.runtime.boot.assemble import initialize_runtime_on_startup

        coordinator = application_lifespan_for(instance, app)
        resource_loop = asyncio.get_running_loop()

        state = instance.runtime_state
        with state.startup_lock:
            if state.status == "failed":
                assert state.startup_error is not None
                raise state.startup_error
            if state.lifespan_active:
                raise RuntimeError("Stackemic runtime lifespan is already active.")
            if state.status != "assembled":
                raise RuntimeError(f"Runtime cannot start from state {state.status!r}")
            ensure_client_surface_exports(instance)
            state.lifespan_active = True
            state.status = "starting"
        if coordinator is not None:
            coordinator.begin_resource_start(resource_loop)

        router = getattr(app, "router", None)
        startup = getattr(router, "startup", None)
        shutdown = getattr(router, "shutdown", None)
        startup_complete = False

        async def _startup_router() -> None:
            if callable(startup):
                await startup()

        async def _shutdown_router() -> None:
            if callable(shutdown):
                await shutdown()

        async def _close_database() -> None:
            await asyncio.to_thread(instance.database.close)

        try:
            async with AsyncExitStack() as stack:
                stack.push_async_callback(_close_database)
                await initialize_runtime_on_startup(instance)
                await instance._managed_execution.start()
                stack.push_async_callback(instance._managed_execution.stop)

                await instance.embedding_runtime.start()
                stack.push_async_callback(instance.embedding_runtime.stop)

                # A worker enqueues durable jobs but never runs them: the main process
                # owns the job worker, the node network, and the lifecycle hooks.
                in_worker = current_worker() is not None
                jobs = None if in_worker else getattr(instance, "jobs", None)
                from stackemic.runtime.serve.execution.services import endpoint_service_is_lazy

                lazy_jobs = jobs is not None and endpoint_service_is_lazy(
                    instance, "jobs", application_id=None
                )
                if jobs is not None:
                    lifecycle_owner = instance._lifecycle

                    def _job_runtime_failed(_error: BaseException) -> None:
                        # The runtime cannot restart: the host starts a new process.
                        # Without a host, readiness reports the failure.
                        lifecycle_owner.request_host_stop("job_runtime_failed")

                    stack.callback(jobs.add_failure_hook(_job_runtime_failed))
                if jobs is not None and lazy_jobs:
                    jobs.bind_host_loop(asyncio.get_running_loop())
                    stack.push_async_callback(jobs.stop)
                job_task = (
                    asyncio.create_task(jobs.run()) if jobs is not None and not lazy_jobs else None
                )
                if jobs is not None and not lazy_jobs:

                    async def _stop_jobs() -> None:
                        from stackemic.runtime.jobs.runtime import wait_for_job_runtime_end

                        await jobs.stop()
                        if job_task is not None:
                            # The stop may cancel a running attempt, and the job task
                            # then ends cancelled; the shutdown itself goes on.
                            await wait_for_job_runtime_end(job_task, reported=jobs.failure)

                    stack.push_async_callback(_stop_jobs)

                network = getattr(instance, "network", None)
                if jobs is not None and lazy_jobs and jobs.scheduled_operations():
                    raise RuntimeError("Scheduled durable jobs require eager durable jobs.")
                if network is not None and not in_worker:
                    if jobs is not None and lazy_jobs and network.requires_eager_jobs:
                        raise RuntimeError(
                            "Routed durable jobs and runner queues require eager durable jobs."
                        )
                    await network.start()
                    stack.push_async_callback(network.stop)

                network_tasks = getattr(instance, "network_tasks", None)
                if (
                    network_tasks is not None
                    and not in_worker
                    and (network is None or network.state == "joined")
                ):
                    await network_tasks.start()
                    stack.push_async_callback(network_tasks.stop)

                if has_plugin_lifespan_hooks:
                    await stack.enter_async_context(instance._plugin_manager.lifespan(instance))

                stack.push_async_callback(_shutdown_router)
                await _startup_router()
                # Every process of the application ran the same code up to here.
                instance.events.bus.seal()
                if not in_worker:
                    lifecycle = instance._lifecycle
                    start_event = await lifecycle.run_start(app_name=str(instance.name))
                    stack.push_async_callback(
                        lifecycle.run_stop,
                        start=start_event,
                        timeout_seconds=float(instance.shutdown_timeout_seconds),
                    )
                with state.startup_lock:
                    state.status = "ready"
                # Dev discovery publishes only a runtime that takes traffic, so a
                # registered origin never answers runtime_not_ready.
                # A worker serves no traffic of its own, so it registers no runtime.
                if needs_runtime_registration and not in_worker:
                    if installed_runtime_origin() is not None:
                        # The service registers it once its server listens.
                        add_started_application(instance)
                    elif not register_runtime_instance(instance):
                        schedule_runtime_registration_retry(instance)
                if coordinator is not None:
                    coordinator.mark_resource_ready()

                    async def _mark_resource_closing() -> None:
                        coordinator.mark_resource_closing()

                    stack.push_async_callback(_mark_resource_closing)
                startup_complete = True
                yield
        except BaseException as exc:
            if coordinator is not None:
                coordinator.mark_resource_failed(exc)
            if not startup_complete:
                with state.startup_lock:
                    state.startup_error = exc
                    state.status = "failed"
            raise
        finally:
            if coordinator is not None:
                coordinator.close_resource_loop(resource_loop)
            with state.startup_lock:
                state.lifespan_active = False
                if state.status != "failed":
                    state.status = "assembled"

    return _lifespan


__all__ = ["build_lifespan_context"]
