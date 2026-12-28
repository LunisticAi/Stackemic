"""Run network tasks under leases: plugin tasks, Stack @network methods, and the schedule loops."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import inspect
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import (
    TYPE_CHECKING,
    Any,
    AsyncIterator,
    Awaitable,
    Callable,
    Coroutine,
    Literal,
    Sequence,
    cast,
)

from stackemic.core.contracts.commit import CommitPolicy
from stackemic.core.execution.contracts import ExecutionRequest
from stackemic.core.session import Session
from stackemic.embeddings.proxy import Embeddings
from stackemic.mesh.scope import resolve
from stackemic.runtime.leases import Lease, LeaseRefused, LeaseUnavailable
from stackemic.runtime.serve.execution.context import build_endpoint_context
from stackemic.runtime.serve.execution.scope import ExecutionScope
from stackemic.vectors.proxy import Vectors

if TYPE_CHECKING:
    from stackemic.plugins.sdk.contribution import NetworkTask

logger = logging.getLogger("stackemic.network_tasks")

LeaseScope = Literal["local", "network"]


@dataclass(frozen=True)
class NetworkTaskEntry:
    """What the runner supervises: one task that runs while this node holds a lease."""

    name: str
    permission: str | None
    scope: LeaseScope
    ttl_seconds: float
    run: Callable[[Lease], Awaitable[None]]

    @property
    def lease_name(self) -> str:
        return f"network.{self.name}"


@dataclass(frozen=True)
class NetworkTaskOperationSpec:
    """A mounted ``@network`` operation, shaped like the route spec that the pipeline reads."""

    id: str
    stack_name: str
    owner: str
    method_name: str
    path: str
    handler: Callable[..., Any]
    name: str
    permission: str | None
    ttl_seconds: float
    scope: LeaseScope
    application_id: str | None = None
    owner_model_id: str | None = None
    stack_scope_id: str | None = None
    http_method: str = "NETWORK"
    watchers: None = None

    @property
    def commit_policy(self) -> CommitPolicy:
        return CommitPolicy.COMMIT_ON_SUCCESS


def stack_network_task_entries(app: Any) -> tuple[NetworkTaskEntry, ...]:
    """One entry for each ``@network`` method of the application graph."""

    application_ids = dict(getattr(app, "_stack_application_ids", {}) or {})
    entries: list[NetworkTaskEntry] = []
    for item in app.config.iter_network_tasks():
        operation = NetworkTaskOperationSpec(
            id=item.id,
            stack_name=item.stack_name,
            owner=item.owner,
            method_name=item.method_name,
            path=item.path,
            handler=app.config.get_network_task_handler(item.id),
            name=item.name,
            permission=item.permission,
            ttl_seconds=item.ttl_seconds,
            scope=item.scope.value if item.scope is not None else "local",  # type: ignore[arg-type]
            application_id=application_ids.get(str(item.stack_scope_id or "")),
            owner_model_id=item.id.partition(":")[0],
            stack_scope_id=item.stack_scope_id,
        )
        entries.append(
            NetworkTaskEntry(
                name=operation.name,
                permission=operation.permission,
                scope=operation.scope,
                ttl_seconds=operation.ttl_seconds,
                run=functools.partial(_run_stack_network_task, app, operation),
            )
        )
    return tuple(entries)


def plugin_network_task_entry(app: Any, task: NetworkTask) -> NetworkTaskEntry:
    network = getattr(app, "network", None)
    scope, _ = resolve(
        kind="network_task",
        declared=task.scope,
        override=None,
        mode=network.config.scope if network is not None else "local",
        networked=network is not None,
    )
    return NetworkTaskEntry(
        name=task.name,
        permission=task.permission,
        scope=scope,  # type: ignore[arg-type]
        ttl_seconds=task.ttl_seconds,
        run=task.run,
    )


async def _run_stack_network_task(
    app: Any, operation: NetworkTaskOperationSpec, lease: Lease
) -> None:
    executor = app._managed_execution.executor
    bindings = executor.bindings_for(operation)  # type: ignore[arg-type]
    request = ExecutionRequest(
        route_spec=operation,  # type: ignore[arg-type]
        payload={},
        state={"lease": lease, "stack_name": operation.stack_name},
    )
    context = build_endpoint_context(
        route_spec=operation,  # type: ignore[arg-type]
        execution_request=request,
        transaction=None,
        events_api=bindings.events_api,
        audit_api=bindings.audit_api,
        app=app,
        capability_app=getattr(bindings, "owner_app", None),
    )

    @asynccontextmanager
    async def transaction() -> AsyncIterator[None]:
        # A lost lease raises inside the scope, so the scope rolls back.
        lease.check()
        async with ExecutionScope(
            app=app,
            config=app.config,
            bindings=bindings,
            operation_spec=operation,
            execution_request=request,
            detached=True,
        ) as scope:
            yield
            lease.check()
            scope.mark_success()

    lease._transaction = transaction
    with (
        Session.use(None),
        Vectors.use(getattr(app, "vector_backend", None)),
        Embeddings.use(getattr(app, "embedding_runtime", None)),
    ):
        result = operation.handler(context)
        if inspect.isawaitable(result):
            await result


class NetworkTaskRunner:
    """Run each entry on the node that holds its lease, and stop it when the lease is lost."""

    def __init__(self, app: Any, entries: Sequence[NetworkTaskEntry]) -> None:
        names: set[str] = set()
        for entry in entries:
            if entry.name in names:
                raise ValueError(f"Two network tasks share the name {entry.name!r}.")
            names.add(entry.name)
        self._app = app
        self._entries = tuple(entries)
        self._supervisors: list[asyncio.Task[None]] = []

    @property
    def entries(self) -> tuple[NetworkTaskEntry, ...]:
        return self._entries

    async def start(self) -> None:
        if not self._entries or self._supervisors:
            return
        self._supervisors = [
            asyncio.create_task(
                self._supervise(entry), name=f"stackemic-network-task-supervisor-{entry.name}"
            )
            for entry in self._entries
        ]

    async def stop(self) -> None:
        supervisors, self._supervisors = self._supervisors, []
        for supervisor in supervisors:
            supervisor.cancel()
        for supervisor in supervisors:
            with contextlib.suppress(asyncio.CancelledError):
                await supervisor

    def _eligible(self, entry: NetworkTaskEntry) -> bool:
        network = getattr(self._app, "network", None)
        return network is None or network.has_permission(entry.permission)

    async def _supervise(self, entry: NetworkTaskEntry) -> None:
        pause = entry.ttl_seconds / 3
        refused = False
        while True:
            lease = None
            try:
                if self._eligible(entry):
                    lease = await self._app.leases.acquire(
                        entry.lease_name, ttl_seconds=entry.ttl_seconds, network=entry.scope
                    )
            except LeaseUnavailable:
                lease = None
            except LeaseRefused as error:
                # The policy of the admin node can change at its restart, so the runner keeps trying.
                if not refused:
                    logger.warning("network task %s cannot take its lease: %s", entry.name, error)
                refused = True
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("network task %s could not take its lease", entry.name)
            if lease is not None:
                await self._hold(entry, lease)
            await asyncio.sleep(pause)

    async def _hold(self, entry: NetworkTaskEntry, lease: Lease) -> None:
        leases = self._app.leases
        keeper = asyncio.create_task(leases.keep(lease), name=f"stackemic-lease-keep-{entry.name}")
        task = asyncio.create_task(
            cast(Coroutine[Any, Any, None], entry.run(lease)),
            name=f"stackemic-network-task-{entry.name}",
        )
        lost = asyncio.create_task(lease.lost.wait())
        try:
            await asyncio.wait({task, lost}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            keeper.cancel()
            lost.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await keeper
            with contextlib.suppress(asyncio.CancelledError):
                await lost
            await self._stop_task(entry, task, lease)
            await leases.release(lease)

    async def _stop_task(
        self, entry: NetworkTaskEntry, task: asyncio.Task[None], lease: Lease
    ) -> None:
        # ``lost`` is the stop signal of a network task. The task has the shutdown timeout to end,
        # but never past the holder deadline: after it, another node may hold the lease.
        remaining = lease._deadline - lease._clock()
        lease.lost.set()
        timeout = max(
            0.0, min(float(getattr(self._app, "shutdown_timeout_seconds", 5.0)), remaining)
        )
        try:
            async with asyncio.timeout(timeout):
                await asyncio.shield(task)
        except asyncio.TimeoutError:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        except asyncio.CancelledError:
            task.cancel()
            raise
        except Exception:
            logger.exception("network task %s failed", entry.name)


__all__ = [
    "NetworkTaskEntry",
    "NetworkTaskOperationSpec",
    "NetworkTaskRunner",
    "plugin_network_task_entry",
    "stack_network_task_entries",
]
