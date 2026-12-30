from __future__ import annotations

import asyncio
import hashlib
import inspect
import logging
import time
import uuid
from contextlib import contextmanager
from dataclasses import replace
from enum import Enum
from functools import partial
from typing import Any, Callable, Iterator, Mapping

import anyio

from stackemic.core.execution.contracts import ExecutionRequest
from stackemic.core.identity.tenancy import current_tenant
from stackemic.core.models.decorators import FRAMEWORK_JOB_ATTRIBUTE
from stackemic.core.session import Session
from stackemic.databases.pool import run_off_serving_loop
from stackemic.embeddings.proxy import Embeddings
from stackemic.mesh.admission import JobPolicy, validate_priority, validate_requirements
from stackemic.mesh.config import validate_job_queue
from stackemic.mesh.resources import DEMAND_KEYS, JobDemand
from stackemic.runtime.serve.execution.context import build_endpoint_context
from stackemic.runtime.serve.execution.scope import current_execution_scope
from stackemic.vectors.proxy import Vectors

from .config import JobsConfig
from .contention import JobStoreContended, contention_backoff_seconds
from .context import (
    ClaimedJob,
    JobCancellationRequested,
    JobHandle,
    JobLeaseLost,
    JobMove,
    JobProtocolError,
    JobStatus,
    child_job_key,
    namespaced_job_key,
    public_job_key,
)
from .execution import (
    JobExecutionContext,
    _JobFinished,
    current_job_execution,
    use_job_execution,
)
from .registry import JobOperationRegistry, JobOperationSpec
from .store import JobStore

_logger = logging.getLogger(__name__)
_SCHEDULE_KEY_PREFIX = "schedule:"


def _check_payload(spec: JobOperationSpec, payload: Mapping[str, Any]) -> None:
    try:
        inspect.signature(spec.handler).bind(object(), **dict(payload))
    except TypeError as exc:
        raise TypeError(f"Invalid payload for durable job {spec.id}: {exc}") from exc


def _local_demand(requirements: Mapping[str, Any]) -> dict[str, Any]:
    """What a job that stays on its node keeps of its requirements: the capacity it uses."""

    demand = {key: value for key, value in requirements.items() if key in DEMAND_KEYS}
    JobDemand.of(demand)  # the values of a call and of its decorator can disagree
    return demand


def _capacity_key(claim: ClaimedJob) -> tuple[str, ...]:
    """The name of the reservation of ``claim`` in the ledger of the node."""

    if claim.dispatch_id is not None:
        return ("dispatch", str(claim.origin_node), claim.dispatch_id)
    return ("job", claim.id)


def _check_placement_timeout(seconds: float | None) -> None:
    if seconds is not None and not seconds > 0:
        raise ValueError("placement_timeout_seconds must be > 0")


def _renewal_cause(loop_lag: float, waited: float, boundary_open: bool) -> str:
    """Why a lease renewal came late: a blocked event loop, a held job lock, or slow writes."""

    behind = " behind an open job boundary (checkpoint, finish, or cancellation probe)"
    return (
        f"The event loop woke the heartbeat {loop_lag:.2f} s late, and the renewal waited "
        f"{waited:.2f} s{behind if boundary_open else ' for the job store'}."
    )


class JobRuntimeState(str, Enum):
    """Monotonic lifecycle states for one durable-job worker pool."""

    NEW = "new"
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    STOPPED = "stopped"
    FAILED = "failed"


async def wait_for_job_runtime_end(
    task: asyncio.Task[Any],
    *,
    reported: BaseException | None = None,
) -> None:
    """Wait until a job runtime task ends; raise only an error nobody reported yet.

    A stop cancels the job attempts that outlive the grace period, so the runtime task
    can end cancelled. That cancellation belongs to the stop, not to the caller: the
    caller's own cancellation still interrupts the wait. The runtime logs and reports
    the error that ends it (``reported``) as soon as it fails, so the wait does not
    raise that error a second time.
    """

    await asyncio.wait({task})
    if task.cancelled():
        return
    error = task.exception()
    if error is not None and error is not reported:
        raise error


class JobRuntime:
    """Checkpointed, sessionless durable-job API and lifespan worker."""

    def __init__(self, app: Any, config: JobsConfig) -> None:
        self.app = app
        self.config = config
        self.worker_id = f"{app.name}:{uuid.uuid4()}"
        application = str(getattr(app, "project_key", None) or app.name)
        self._store = JobStore(
            application=application,
            engine=app.database_runtime.engine,
            session_factory=app.database_runtime.session_local,
            sqlite_busy_timeout_seconds=config.sqlite_busy_timeout_seconds,
            node_id=None,
            live=getattr(app, "live", None),
        )
        self._store.on_committed = self._wake_for_committed
        self._registry_cache: JobOperationRegistry | None = None
        self._state = JobRuntimeState.NEW
        self._wake_event: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._claimer: asyncio.Task[None] | None = None
        # Each attempt of the claimer with its job, from the claim until the attempt ended.
        self._executions: dict[asyncio.Task[None], str] = {}
        self._execution_failure: BaseException | None = None
        self._active: dict[str, asyncio.Task[Any]] = {}
        self._run_task: asyncio.Task[None] | None = None
        self._host_loop: asyncio.AbstractEventLoop | None = None
        self._lazy = False
        # In a worker, the main process runs the jobs and gets each wake.
        self._relay: Callable[..., None] | None = None
        self._failure_hooks: list[Callable[[BaseException], None]] = []
        self._failure: BaseException | None = None

    @property
    def _registry(self) -> JobOperationRegistry:
        if self._registry_cache is None:
            self._registry_cache = JobOperationRegistry(self.app)
        return self._registry_cache

    def operation_ids(self) -> frozenset[str]:
        """The IDs of the mounted ``@job`` operations of this application."""

        return frozenset(spec.id for spec in self._registry.all())

    def running_limits(self) -> dict[str, int]:
        """`@job(max_running=...)` of each mounted operation that declares one."""

        return {
            spec.id: spec.max_running
            for spec in self._registry.all()
            if spec.max_running is not None
        }

    @property
    def slots_free(self) -> int:
        """How many jobs this runtime can start now."""

        return max(0, self.config.max_concurrent_jobs - len(self._executions))

    def _slots_changed(self) -> None:
        network = getattr(self.app, "network", None)
        if network is not None:
            network.resources_changed()

    def spec_of(self, operation: Callable[..., Any]) -> JobOperationSpec | None:
        """The mounted ``@job`` operation of a job method; ``None`` for any other callable."""

        return self._registry.resolve_callable(operation)

    def policy_of(self, operation: str) -> JobPolicy:
        """The job policy of the application that owns the mounted operation."""

        spec = self._registry.resolve_id(operation)
        if spec is None:
            return getattr(self.app, "_root_job_policy", JobPolicy())
        return spec.policy

    def routable_operation_ids(self) -> frozenset[str]:
        """The IDs of the mounted ``@job`` operations with a network queue."""

        return frozenset(spec.id for spec in self._registry.all() if spec.queue != "local")

    @property
    def state(self) -> JobRuntimeState:
        return self._state

    @property
    def _is_stopping(self) -> bool:
        return self._state in {
            JobRuntimeState.STOPPING,
            JobRuntimeState.STOPPED,
            JobRuntimeState.FAILED,
        }

    @property
    def failure(self) -> BaseException | None:
        """The error that ended the runtime, once it is ``FAILED``."""

        return self._failure

    @property
    def _stop_requested(self) -> bool:
        """A stop was asked for: only then does a worker release the attempt it holds."""

        return self._state in {JobRuntimeState.STOPPING, JobRuntimeState.STOPPED}

    def add_failure_hook(self, hook: Callable[[BaseException], None]) -> Callable[[], None]:
        """Call ``hook`` with the error that ends the runtime; return a remover.

        The runtime ends with an error only when a worker task itself fails, and
        it cannot restart: the hook is how its host learns that no job runs any more.
        """

        self._failure_hooks.append(hook)

        def remove() -> None:
            if hook in self._failure_hooks:
                self._failure_hooks.remove(hook)

        return remove

    def _report_failure(self, error: BaseException) -> None:
        for hook in tuple(self._failure_hooks):
            try:
                hook(error)
            except Exception:
                _logger.exception("Durable-job runtime failure hook %r failed", hook)

    def scheduled_operations(self) -> tuple[JobOperationSpec, ...]:
        """The mounted ``@job`` operations that have a schedule."""

        return tuple(spec for spec in self._registry.all() if spec.schedule is not None)

    def scheduled_occurrence_waiting(self, session: Any, spec: JobOperationSpec) -> bool:
        """Whether an occurrence of the scheduled ``spec`` still waits to start."""

        if spec.queue != "local":
            waiting: bool = self.app.network.dispatch.has_waiting(
                session, operation=spec.id, key_prefix=_SCHEDULE_KEY_PREFIX
            )
        else:
            waiting = self._store.has_waiting(
                session, operation=spec.id, key_prefix=_SCHEDULE_KEY_PREFIX
            )
        return waiting

    def enqueue_scheduled(self, session: Any, spec: JobOperationSpec, due: float) -> JobHandle:
        """Enqueue the job of one due time in ``session``; the same due time enqueues once."""

        key = (
            f"{_SCHEDULE_KEY_PREFIX}{int(due)}:{hashlib.sha256(spec.id.encode()).hexdigest()[:32]}"
        )
        route = spec.queue if spec.queue != "local" else None
        if route is not None:
            return self.app.network.dispatch.enqueue(  # type: ignore[no-any-return]
                session,
                operation=spec.id,
                payload={},
                idempotency_key=key,
                queue=route,
                max_attempts=self.config.max_attempts,
                request_id=None,
                requirements=dict(spec.requirements),
                placement_timeout_seconds=None,
            )
        return self._store.enqueue(
            session,
            operation=spec.id,
            payload={},
            idempotency_key=key,
            max_attempts=self.config.max_attempts,
            request_id=None,
            requirements=_local_demand(spec.requirements),
        )

    def enqueue(
        self,
        operation: Any,
        payload: Mapping[str, Any],
        *,
        idempotency_key: str,
        max_attempts: int | None = None,
        queue: str | None = None,
        requirements: Mapping[str, Any] | None = None,
        placement_timeout_seconds: float | None = None,
        priority_seconds: float | None = None,
    ) -> JobHandle:
        return self._enqueue(
            operation,
            payload,
            idempotency_key=idempotency_key,
            max_attempts=max_attempts,
            queue=queue,
            requirements=requirements,
            placement_timeout_seconds=placement_timeout_seconds,
            priority_seconds=priority_seconds,
            framework=False,
        )

    async def aenqueue(
        self,
        operation: Any,
        payload: Mapping[str, Any],
        *,
        idempotency_key: str,
        max_attempts: int | None = None,
        queue: str | None = None,
        requirements: Mapping[str, Any] | None = None,
        placement_timeout_seconds: float | None = None,
        priority_seconds: float | None = None,
    ) -> JobHandle:
        """Enqueue as ``enqueue()``, without blocking an event loop that serves requests.

        The job row joins the same transaction. On a serving event loop, the enqueue writes in
        a worker thread, where the wait for the SQLite write lock lasts up to
        ``busy_timeout_seconds`` and the loop keeps serving. On any other thread, it runs
        directly.
        """

        handle: JobHandle = await run_off_serving_loop(
            partial(
                self.enqueue,
                operation,
                payload,
                idempotency_key=idempotency_key,
                max_attempts=max_attempts,
                queue=queue,
                requirements=requirements,
                placement_timeout_seconds=placement_timeout_seconds,
                priority_seconds=priority_seconds,
            )
        )
        return handle

    def enqueue_framework(
        self, operation: Any, payload: Mapping[str, Any], *, idempotency_key: str
    ) -> JobHandle:
        """Enqueue a local job that Stackemic owns, also inside a tenant request.

        Only an operation marked with `FRAMEWORK_JOB_ATTRIBUTE`, such as the embedded-index sync
        job, is accepted. Such a job runs framework code that keeps each row in its own tenant,
        so the tenant refusal of `enqueue()` does not apply to it. It never routes.
        """

        spec = self._registry.resolve_callable(operation)
        if spec is None or not getattr(spec.handler, FRAMEWORK_JOB_ATTRIBUTE, False):
            raise PermissionError("jobs.enqueue_framework() accepts only a Stackemic framework job")
        return self._enqueue(
            operation,
            payload,
            idempotency_key=idempotency_key,
            max_attempts=None,
            queue=None,
            requirements=None,
            placement_timeout_seconds=None,
            priority_seconds=None,
            framework=True,
        )

    def _enqueue(
        self,
        operation: Any,
        payload: Mapping[str, Any],
        *,
        idempotency_key: str,
        max_attempts: int | None,
        queue: str | None,
        requirements: Mapping[str, Any] | None,
        placement_timeout_seconds: float | None,
        priority_seconds: float | None,
        framework: bool,
    ) -> JobHandle:
        scope = current_execution_scope()
        parent: JobExecutionContext | None = None
        if scope is None or scope.app is not self.app:
            parent = current_job_execution()
            if parent is None or parent.runtime is not self:
                raise RuntimeError(
                    "jobs.enqueue() requires an active managed Stackemic transaction or a "
                    "durable job boundary"
                )
        if not framework and current_tenant() is not None:
            # A durable job runs without a tenant; a tenant request must not start one.
            raise PermissionError(
                "jobs.enqueue() is refused inside a trusted tenant scope: a durable job runs "
                "without a tenant"
            )
        spec = self._registry.resolve_callable(operation)
        if spec is None:
            raise LookupError("jobs.enqueue() accepts only a mounted @job operation")
        _check_payload(spec, payload)
        attempts = self.config.max_attempts if max_attempts is None else int(max_attempts)
        if attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        _check_placement_timeout(placement_timeout_seconds)
        if parent is None:
            assert scope is not None
            request_id = getattr(scope.execution_request, "request_id", None)
            ownership = getattr(scope.endpoint_context, "ownership", None)
            storage_key = (
                namespaced_job_key(ownership, idempotency_key)
                if ownership is not None
                else idempotency_key
            )
        else:
            # A child job inherits the request ID and the ownership namespace of its parent,
            # so it cannot leave the tenant namespace that the parent was enqueued in.
            claim = parent.claim_for_child_enqueue()
            request_id = claim.request_id
            storage_key = child_job_key(claim.idempotency_key, idempotency_key)
        if queue is not None:
            validate_job_queue(queue)
        given = validate_requirements(requirements or {})
        scope_value = queue if queue is not None else spec.queue
        route = scope_value if scope_value != "local" else None
        if route is not None and framework:
            raise ValueError(f"Framework job {spec.id} runs only on its own node")
        if route is not None:
            node_network = getattr(self.app, "network", None)
            if node_network is None:
                raise RuntimeError("Routed durable jobs require network=Network(...).")
            if spec.queue == "local":
                # A runner runs only the operations that it declares with a network queue, so
                # a dispatch row for a local operation would wait without end.
                raise ValueError(
                    f"jobs.enqueue(queue={queue!r}) cannot route {spec.id}: the operation runs "
                    "only on its own node. Declare a network queue with @job(queue=...) or "
                    "Network(scopes={operation: ...}) on the origin and on the runners; the "
                    "call queue= then chooses the queue for one call."
                )
            node_network.require_member("A routed durable job")
            routed: JobHandle = node_network.dispatch.enqueue(
                Session.require_bound(),
                operation=spec.id,
                payload=payload,
                idempotency_key=storage_key,
                queue=route,
                max_attempts=attempts,
                request_id=request_id,
                requirements=validate_requirements({**spec.requirements, **given}),
                placement_timeout_seconds=placement_timeout_seconds,
                priority_seconds=(
                    0.0 if priority_seconds is None else validate_priority(priority_seconds)
                ),
            )
            if parent is not None:
                parent.note_child_enqueued()
            return replace(routed, idempotency_key=idempotency_key)
        if not given.keys() <= DEMAND_KEYS or any(
            value is not None for value in (placement_timeout_seconds, priority_seconds)
        ):
            raise ValueError(
                "requirements other than cpus, memory_bytes, gpu, gpu_memory_bytes, and gpu_vendor, "
                "placement_timeout_seconds, and priority_seconds need a routed job"
            )
        handle = self._store.enqueue(
            Session.require_bound(),
            operation=spec.id,
            payload=payload,
            idempotency_key=storage_key,
            max_attempts=attempts,
            request_id=request_id,
            requirements=_local_demand({**spec.requirements, **given}),
            framework=framework,
        )
        if parent is None:
            # The workers wake after the caller commits the job: before, they cannot see it.
            self._activate_from_enqueue(scope)
        else:
            # The workers wake after the boundary commits the child.
            parent.note_child_enqueued()
        return replace(handle, idempotency_key=idempotency_key)

    def bind_network(self, network: Any) -> None:
        """Identify local jobs and workers by the node ID of the configured network."""

        self.worker_id = f"{network.node_id}:{uuid.uuid4()}"
        self._store.node_id = network.node_id

    def bind_host_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._host_loop = loop
        self._lazy = True

    def relay_to(self, send: Callable[..., None], *, lazy: bool) -> None:
        """In a worker, wake the job runtime of the main process after each commit."""

        self._relay = send
        self._lazy = lazy
        self._store.on_committed = lambda _states: send("jobs.wake")

    def wake_for_worker(self) -> None:
        """Wake for a job that a worker committed. Safe to call from any thread."""

        if self._lazy and self._state is JobRuntimeState.NEW:
            self._start_lazy()
        else:
            self._wake()

    def _activate_from_enqueue(self, scope: Any) -> None:
        if not self._lazy or self._state is not JobRuntimeState.NEW:
            return
        route_spec = getattr(scope, "operation_spec", None)
        if "jobs" not in tuple(getattr(route_spec, "autostart", ()) or ()):
            raise RuntimeError(
                "Dormant durable jobs require autostart='jobs' on the enqueueing endpoint."
            )
        if self._relay is None:
            self._start_lazy()

    def _start_lazy(self) -> None:
        loop = self._host_loop
        if loop is None:
            raise RuntimeError("Durable-job host loop is unavailable for endpoint activation.")

        def schedule() -> None:
            if self._run_task is None:
                self._run_task = asyncio.create_task(self.run(), name="stackemic-job-runtime")

        loop.call_soon_threadsafe(schedule)

    def get(self, job_id: str) -> JobStatus | None:
        network = getattr(self.app, "network", None)
        if network is not None:
            scope = current_execution_scope()
            bound = Session.require_bound() if scope is not None and scope.app is self.app else None
            dispatched: JobStatus | None = network.dispatch.get(str(job_id), session=bound)
            if dispatched is not None:
                return replace(
                    dispatched, idempotency_key=public_job_key(dispatched.idempotency_key)
                )
        status = self._store.get(str(job_id))
        return (
            replace(status, idempotency_key=public_job_key(status.idempotency_key))
            if status is not None
            else None
        )

    def move(
        self,
        job_id: str,
        *,
        queue: str,
        payload: Mapping[str, Any] | None = None,
        requirements: Mapping[str, Any] | None = None,
        placement_timeout_seconds: float | None = None,
        priority_seconds: float | None = None,
    ) -> JobMove | None:
        """Move a routed job that no runner has claimed to ``queue``, on its origin.

        An argument left at ``None`` keeps the value of the job. A job that a runner claimed, or
        that ended, stays as it is: ``JobMove.moved`` is then ``False``. The move joins the active
        transaction, as ``cancel()`` does. An unknown job gives ``None``.
        """

        if current_tenant() is not None:
            raise PermissionError("jobs.move() is refused inside a trusted tenant scope")
        validate_job_queue(queue)
        if queue == "local":
            raise ValueError("jobs.move() needs a network queue: a routed job cannot become local")
        _check_placement_timeout(placement_timeout_seconds)
        placed = None if requirements is None else validate_requirements(requirements)
        priority = None if priority_seconds is None else validate_priority(priority_seconds)
        network = getattr(self.app, "network", None)
        if network is None:
            raise RuntimeError("Routed durable jobs require network=Network(...).")
        network.require_member("A routed durable job")
        scope = current_execution_scope()
        parent = current_job_execution()
        session = None
        if scope is not None and scope.app is self.app:
            session = Session.require_bound()
        elif parent is not None and parent.runtime is self and parent.joins_boundary("jobs.move()"):
            session = Session.require_bound()
        job_id = str(job_id)
        if payload is not None:
            job = network.dispatch.get(job_id, session=session)
            if job is not None:
                spec = self._registry.resolve_id(job.operation)
                if spec is None:
                    raise LookupError(f"jobs.move() needs the mounted operation {job.operation}")
                _check_payload(spec, payload)
        result: JobMove | None = network.dispatch.move(
            job_id,
            queue=queue,
            payload=payload,
            requirements=placed,
            placement_timeout_seconds=placement_timeout_seconds,
            priority_seconds=priority,
            session=session,
        )
        if result is None:
            if self._store.get(job_id, session=session) is not None:
                raise ValueError(f"jobs.move() cannot move the local job {job_id}")
            return None
        status = result.status
        return replace(
            result,
            status=replace(status, idempotency_key=public_job_key(status.idempotency_key)),
        )

    async def amove(
        self,
        job_id: str,
        *,
        queue: str,
        payload: Mapping[str, Any] | None = None,
        requirements: Mapping[str, Any] | None = None,
        placement_timeout_seconds: float | None = None,
        priority_seconds: float | None = None,
    ) -> JobMove | None:
        """Move as ``move()``, without blocking an event loop that serves requests."""

        moved: JobMove | None = await run_off_serving_loop(
            partial(
                self.move,
                job_id,
                queue=queue,
                payload=payload,
                requirements=requirements,
                placement_timeout_seconds=placement_timeout_seconds,
                priority_seconds=priority_seconds,
            )
        )
        return moved

    def cancel(self, job_id: str, *, reason: str | None = None) -> JobStatus | None:
        scope = current_execution_scope()
        session = Session.require_bound() if scope is not None and scope.app is self.app else None
        network = getattr(self.app, "network", None)
        if network is not None:
            dispatched: JobStatus | None = network.dispatch.cancel(
                str(job_id), reason=reason, session=session
            )
            if dispatched is not None:
                return replace(
                    dispatched, idempotency_key=public_job_key(dispatched.idempotency_key)
                )
        status = self._store.cancel(str(job_id), reason=reason, session=session)
        self._wake()
        return (
            replace(status, idempotency_key=public_job_key(status.idempotency_key))
            if status is not None
            else None
        )

    async def run(self) -> None:
        if self._state in {JobRuntimeState.STOPPING, JobRuntimeState.STOPPED}:
            self._state = JobRuntimeState.STOPPED
            return
        if self._state is JobRuntimeState.FAILED:
            raise RuntimeError("Durable-job runtime cannot restart after failure")
        if self._state is not JobRuntimeState.NEW:
            raise RuntimeError(f"Durable-job runtime cannot run from state {self._state.value!r}")
        self._state = JobRuntimeState.STARTING
        failure: BaseException | None = None
        try:
            self._loop = asyncio.get_running_loop()
            self._wake_event = asyncio.Event()
            slots = asyncio.Semaphore(self.config.max_concurrent_jobs)
            self._claimer = asyncio.create_task(
                self._claim_loop(slots), name="stackemic-job-claimer"
            )
            self._state = JobRuntimeState.RUNNING
            await self._claimer
            # The claimer ends at a stop; the attempts that still run end with the stop.
            await asyncio.gather(*self._executions, return_exceptions=True)
            self._raise_execution_failure()
        except asyncio.CancelledError:
            self._state = JobRuntimeState.STOPPING
            raise
        except BaseException as exc:
            self._state = JobRuntimeState.FAILED
            failure = exc
            self._failure = exc
            _logger.error(
                "Durable-job runtime %s failed: no job runs in this process any more.",
                self.worker_id,
                exc_info=exc,
            )
            raise
        finally:
            tasks = [task for task in (self._claimer, *self._executions) if task is not None]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self._claimer = None
            self._executions.clear()
            self._execution_failure = None
            self._wake_event = None
            self._loop = None
            if self._state is not JobRuntimeState.FAILED:
                self._state = JobRuntimeState.STOPPED
            if failure is not None:
                self._report_failure(failure)

    async def start(self) -> None:
        if self._state is JobRuntimeState.RUNNING:
            return
        if self._run_task is None:
            self._run_task = asyncio.create_task(self.run(), name="stackemic-job-runtime")
        while self._state in {JobRuntimeState.NEW, JobRuntimeState.STARTING}:
            await asyncio.sleep(0)
        if self._state is JobRuntimeState.FAILED:
            await self._run_task

    async def stop(self) -> None:
        if self._state in {JobRuntimeState.STOPPED, JobRuntimeState.FAILED}:
            task = self._run_task
            if task is not None and task is not asyncio.current_task():
                await wait_for_job_runtime_end(task, reported=self._failure)
                self._run_task = None
            return
        if self._state is JobRuntimeState.NEW:
            self._state = JobRuntimeState.STOPPED
            return
        self._state = JobRuntimeState.STOPPING
        self._wake()
        active = tuple(self._active.values())
        if active:
            done, pending = await asyncio.wait(
                active,
                timeout=self.config.cancellation_grace_seconds,
            )
            del done
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        task = self._run_task
        if task is not None and task is not asyncio.current_task():
            await wait_for_job_runtime_end(task)
            self._run_task = None

    async def run_once(self, *, now: float | None = None) -> bool:
        return await self._run_once(now=now) == "worked"

    async def _claim(self, *, now: float | None = None) -> tuple[str, ClaimedJob | None]:
        """Read a candidate in a worker thread, then claim it in one short write.

        The read holds neither the write gate nor its loop lock, so a read that stops blocks no
        other job store write. A candidate that changed since the read is read again.
        """

        limits = self.running_limits()
        store = self._store
        try:
            while True:
                timestamp = float(time.time() if now is None else now)
                # A job whose attempt still runs in this process is never claimed again here,
                # also after its lease expired: the attempt first ends (_execute).
                running_here = tuple({*self._active, *self._executions.values()})
                candidate = await anyio.to_thread.run_sync(
                    partial(store.claim_candidate, limits, timestamp, exclude=running_here)
                )
                if candidate is None:
                    return "idle", None
                claim = await store.run_write(
                    partial(
                        store.claim_from,
                        candidate,
                        worker_id=self.worker_id,
                        lease_seconds=self.config.lease_seconds,
                        now=timestamp,
                        running_limits=limits,
                    )
                )
                if claim is not None:
                    return "claimed", claim
        except JobStoreContended:
            return "contended", None

    async def _run_once(self, *, now: float | None = None) -> str:
        outcome, claim = await self._claim(now=now)
        if claim is None:
            return outcome
        task = asyncio.current_task()
        if task is not None:
            self._active[claim.id] = task
        try:
            await self._execute(claim)
        finally:
            if self._active.get(claim.id) is task:
                del self._active[claim.id]
        return "worked"

    async def _claim_loop(self, slots: asyncio.Semaphore) -> None:
        """Claim one job at a time while a job slot is free; run each claim in its own task.

        One claimer makes one claim transaction at a time, whatever `max_concurrent_jobs` is:
        SQLite lets only one writer work at a time, so more claimers only hold more pooled
        connections while they wait. An enqueue wakes this one claimer, and it claims until no
        job is left or no slot is free.
        """

        backoff_failures = 0
        error_streak = 0
        outcome = "idle"
        while not self._is_stopping:
            await slots.acquire()
            claim: ClaimedJob | None = None
            try:
                self._raise_execution_failure()
                if self._is_stopping:
                    return
                event = self._wake_event
                if event is not None:
                    # An enqueue during the claim sets the event again, so it is not lost.
                    event.clear()
                try:
                    outcome, claim = await self._claim()
                    if outcome == "idle" and await self._pull_routed_work():
                        outcome = "worked"
                except Exception:
                    # A failed claim never ends the runtime and never touches the attempts that
                    # run: the claimer backs off and claims again.
                    error_streak += 1
                    if error_streak & (error_streak - 1) == 0:
                        _logger.exception(
                            "Durable-job worker %s failed %d time(s) in a row; "
                            "it backs off and claims again.",
                            self.worker_id,
                            error_streak,
                        )
                    outcome = "failed"
                else:
                    error_streak = 0
            finally:
                if claim is None:
                    slots.release()
            if claim is not None:
                self._start_execution(claim, slots)
                backoff_failures = 0
                continue
            if outcome == "worked":
                backoff_failures = 0
                continue
            if outcome in {"contended", "failed"}:
                backoff_failures += 1
                delay = contention_backoff_seconds(
                    failure_count=backoff_failures,
                    initial_seconds=self.config.contention_backoff_initial_seconds,
                    maximum_seconds=self.config.contention_backoff_max_seconds,
                )
            else:
                backoff_failures = 0
                delay = self.config.poll_interval_seconds
            await self._wait_for_wake(delay)

    def _start_execution(self, claim: ClaimedJob, slots: asyncio.Semaphore) -> None:
        task = asyncio.create_task(
            self._run_claimed(claim, slots), name=f"stackemic-job-attempt-{claim.id}"
        )
        self._executions[task] = claim.id
        task.add_done_callback(self._execution_ended)
        self._slots_changed()

    async def _run_claimed(self, claim: ClaimedJob, slots: asyncio.Semaphore) -> None:
        try:
            await self._execute(claim)
        except Exception:
            # The attempt could not record its end: its lease returns the job to the queue.
            _logger.exception(
                "Durable-job worker %s could not end job %s attempt %s; its lease returns it.",
                self.worker_id,
                claim.id,
                claim.attempt,
            )
        finally:
            slots.release()

    def _execution_ended(self, task: asyncio.Task[None]) -> None:
        self._executions.pop(task, None)
        self._slots_changed()
        if task.cancelled():
            return
        error = task.exception()
        if error is not None and self._execution_failure is None:
            # Only an error that is not an Exception gets here; it ends the runtime.
            self._execution_failure = error
            self._wake()

    def _raise_execution_failure(self) -> None:
        error = self._execution_failure
        if error is not None:
            raise error

    async def _pull_routed_work(self) -> bool:
        network = getattr(self.app, "network", None)
        if network is None or not network.config.queues or self._is_stopping:
            return False
        pulled: bool = await network.dispatch_client.pull_one()
        return pulled

    async def _wait_for_wake(self, timeout: float) -> None:
        event = self._wake_event
        if event is None or self._is_stopping:
            return
        try:
            async with asyncio.timeout(timeout):
                await event.wait()
        except TimeoutError:
            pass

    async def _retry_attempt_write(
        self,
        job: JobExecutionContext,
        operation: Any,
    ) -> Any:
        failure_count = 0
        shutdown_deadline: float | None = None
        while True:
            try:
                return await self._store.run_write(operation)
            except JobStoreContended:
                failure_count += 1
                if self._is_stopping and shutdown_deadline is None:
                    shutdown_deadline = time.time() + self.config.cancellation_grace_seconds
                deadline = job.lease_expires_at
                if shutdown_deadline is not None:
                    deadline = min(deadline, shutdown_deadline)
                remaining = deadline - time.time()
                if remaining <= 0:
                    return "lease_lost"
                delay = contention_backoff_seconds(
                    failure_count=failure_count,
                    initial_seconds=self.config.contention_backoff_initial_seconds,
                    maximum_seconds=self.config.contention_backoff_max_seconds,
                )
                await asyncio.sleep(min(delay, remaining))

    @contextmanager
    def _reservation(self, claim: ClaimedJob) -> Iterator[None]:
        """Reserve the capacity of ``claim`` for as long as its execution lasts."""

        network = getattr(self.app, "network", None)
        if network is None or network.ledger is None:
            yield
            return
        ledger = network.ledger
        key = _capacity_key(claim)
        ledger.reserve(key, JobDemand.of(claim.requirements), local=claim.dispatch_id is None)
        network.resources_changed()
        try:
            yield
        finally:
            ledger.free(key)
            network.capacity_freed()

    def card_of(self, claim: ClaimedJob) -> str | None:
        network = getattr(self.app, "network", None)
        if network is None or network.ledger is None:
            return None
        card_id: str | None = network.ledger.card_of(_capacity_key(claim))
        return card_id

    def memory_loaded(self, claim: ClaimedJob, gpu_memory_bytes: int | None) -> None:
        network = getattr(self.app, "network", None)
        if network is not None:
            network.work_loaded(_capacity_key(claim), None, gpu_memory_bytes)

    async def _execute(self, claim: ClaimedJob) -> None:
        with self._reservation(claim):
            await self._attempt(claim)

    async def _attempt(self, claim: ClaimedJob) -> None:
        job = JobExecutionContext(
            store=self._store,
            claim=claim,
            config=self.config,
            runtime=self,
            after_commit=self._wake,
        )
        spec = self._registry.resolve_id(claim.operation)
        if spec is None:
            await self._retry_attempt_write(
                job,
                lambda: self._store.fail(
                    claim,
                    LookupError(f"Mounted job operation no longer exists: {claim.operation}"),
                    retry_delay_seconds=0,
                    force_terminal=True,
                ),
            )
            return
        executor = self.app._managed_execution.executor
        bindings = executor.bindings_for(spec)  # type: ignore[arg-type]
        request = ExecutionRequest(
            route_spec=spec,  # type: ignore[arg-type]
            payload=claim.payload,
            request_id=claim.request_id,
            state={"job": job, "stack_name": spec.stack_name},
        )
        endpoint_context = build_endpoint_context(
            route_spec=spec,  # type: ignore[arg-type]
            execution_request=request,
            transaction=None,
            events_api=bindings.events_api,
            audit_api=bindings.audit_api,
            app=self.app,
            capability_app=getattr(bindings, "owner_app", None),
        )

        async def invoke() -> None:
            with (
                Session.use(None),
                Vectors.use(getattr(self.app, "vector_backend", None)),
                Embeddings.use(getattr(self.app, "embedding_runtime", None)),
                use_job_execution(job),
            ):
                result = spec.handler(endpoint_context, **dict(claim.payload))
                if inspect.isawaitable(result):
                    await result
                raise JobProtocolError("Durable job returned without committing job.finish().")

        handler = asyncio.create_task(invoke(), name=f"stackemic-job-{claim.id}")
        heartbeat = asyncio.create_task(
            self._heartbeat_loop(job, handler),
            name=f"stackemic-job-heartbeat-{claim.id}",
        )
        self._active[claim.id] = handler
        try:
            async with asyncio.timeout(self.config.attempt_timeout_seconds):
                await handler
        except _JobFinished:
            return
        except asyncio.CancelledError:
            handler.cancel()
            await asyncio.gather(handler, return_exceptions=True)
            if self._state is JobRuntimeState.FAILED:
                # Another worker ended the runtime; nobody asked this attempt to stop.
                # The claim keeps its lease, and the lease expiry returns the job.
                raise
            if self._stop_requested:
                await self._retry_attempt_write(
                    job,
                    lambda: self._store.release(claim),
                )
                raise
            heartbeat_error: BaseException | None = None
            if heartbeat.done() and not heartbeat.cancelled():
                heartbeat_error = heartbeat.exception()
            await self._retry_attempt_write(
                job,
                lambda: self._store.fail(
                    claim,
                    heartbeat_error or JobCancellationRequested(),
                    retry_delay_seconds=0,
                ),
            )
        except BaseException as exc:
            await self._retry_attempt_write(
                job,
                partial(
                    self._store.fail,
                    claim,
                    exc,
                    retry_delay_seconds=self.config.retry_delay_seconds,
                ),
            )
            if not isinstance(exc, (JobCancellationRequested, JobLeaseLost)):
                _logger.exception("Durable job %s attempt %s failed", claim.id, claim.attempt)
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)
            if self._active.get(claim.id) is handler:
                del self._active[claim.id]

    async def _heartbeat_loop(
        self,
        job: JobExecutionContext,
        handler: asyncio.Task[None],
    ) -> None:
        """Renew the lease of one attempt; cancel its handler when the lease is not renewed in time.

        A renewal can wait behind a job boundary or behind the other job store writes of the
        process. It waits only until the lease expiry minus a stop margin, the smaller of
        cancellation_grace_seconds and the heartbeat interval. Then the worker cancels the handler,
        so the handler stops before another worker can claim the job.
        """

        interval = self.config.resolved_heartbeat_interval_seconds
        margin = min(self.config.cancellation_grace_seconds, interval)
        try:
            while True:
                slept_from = time.monotonic()
                await asyncio.sleep(interval)
                loop_lag = max(0.0, time.monotonic() - slept_from - interval)
                await self._renew_lease(job, margin=margin, loop_lag=loop_lag)
        except JobCancellationRequested:
            await asyncio.sleep(self.config.cancellation_grace_seconds)
            if not handler.done():
                handler.cancel()
        except asyncio.CancelledError:
            raise
        except BaseException:
            handler.cancel()
            raise

    async def _renew_lease(
        self, job: JobExecutionContext, *, margin: float, loop_lag: float
    ) -> None:
        """One lease renewal that waits at most until the lease expiry minus margin."""

        interval = self.config.resolved_heartbeat_interval_seconds
        lease_before = job.lease_expires_at
        boundary_open = job.boundary_open
        started = time.time()
        renewal = asyncio.ensure_future(job.heartbeat())
        try:
            while not renewal.done():
                # A boundary that commits during the wait renews the lease, so read it again.
                remaining = job.lease_expires_at - margin - time.time()
                if remaining <= 0:
                    _logger.warning(
                        "Durable job %s attempt %s did not renew its lease in time: the worker "
                        "cancels the handler %.2f s before the lease expires. %s",
                        job.id,
                        job.attempt,
                        max(0.0, job.lease_expires_at - time.time()),
                        _renewal_cause(loop_lag, time.time() - started, boundary_open),
                    )
                    raise JobLeaseLost(f"Job {job.id} lease was not renewed before it expired.")
                await asyncio.wait({renewal}, timeout=remaining)
            renewal.result()
        finally:
            if not renewal.done():
                renewal.cancel()
                await asyncio.gather(renewal, return_exceptions=True)
        renewed_at = time.time()
        late = renewed_at - (lease_before - self.config.lease_seconds) - interval
        if late > interval:
            _logger.warning(
                "Durable job %s attempt %s renewed its lease %.2f s late, with %.2f s of lease "
                "left. %s",
                job.id,
                job.attempt,
                late,
                max(0.0, lease_before - renewed_at),
                _renewal_cause(loop_lag, renewed_at - started, boundary_open),
            )

    def _wake_for_committed(self, states: frozenset[str]) -> None:
        if "pending" in states:
            self._wake()

    def _wake(self) -> None:
        event = self._wake_event
        loop = self._loop
        if event is None or loop is None:
            return
        loop.call_soon_threadsafe(event.set)


__all__ = ["JobRuntime", "JobRuntimeState", "wait_for_job_runtime_end"]
