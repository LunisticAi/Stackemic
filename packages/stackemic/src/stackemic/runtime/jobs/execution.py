from __future__ import annotations

import asyncio
import hashlib
import time
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, AsyncIterator, Callable, Iterator, Mapping

import anyio

from stackemic.core.session import Session
from stackemic.core.session.commit import use_managed_commit_controller
from stackemic.databases.pool import run_off_serving_loop

from .config import JobsConfig
from .contention import JobStoreContended, contention_backoff_seconds
from .context import (
    ClaimedJob,
    JobCheckpointReceipt,
    JobLeaseLost,
    JobOutcome,
    JobProtocolError,
    public_job_key,
)
from .store import JobStore


class _BoundaryCommitController:
    def __init__(self, db: Any) -> None:
        self.db = db

    def can_commit_explicitly(self, *, nested: bool) -> bool:
        return False

    def commit_explicitly(self, *, nested: bool) -> None:
        self.db.flush()

    async def commit_explicitly_async(self, *, nested: bool) -> None:
        await run_off_serving_loop(self.db.flush)


class _ReadCommitController:
    """Refuse an explicit commit in the body of ``self.job.read()``."""

    def __init__(self, db: Any) -> None:
        self.db = db

    def can_commit_explicitly(self, *, nested: bool) -> bool:
        return False

    def commit_explicitly(self, *, nested: bool) -> None:
        raise JobProtocolError(_READ_COMMIT_MESSAGE)

    async def commit_explicitly_async(self, *, nested: bool) -> None:
        raise JobProtocolError(_READ_COMMIT_MESSAGE)


_READ_COMMIT_MESSAGE = (
    "self.job.read() only reads, so Session.commit() has nothing to commit. Write in the "
    "body of self.job.checkpoint(...) or self.job.finish(...)."
)


class _JobFinished(BaseException):
    pass


_current_job: ContextVar["JobExecutionContext | None"] = ContextVar(
    "stackemic_current_job", default=None
)


@dataclass
class _ActiveBoundary:
    """The boundary whose body runs in the current context.

    A task that the body starts copies the context variable, so the boundary is
    closed when its body ends and a copied reference no longer authorizes writes.
    """

    job: "JobExecutionContext"
    apply: bool
    open: bool = True


_active_boundary: ContextVar[_ActiveBoundary | None] = ContextVar(
    "stackemic_job_boundary", default=None
)


_active_read: ContextVar["JobExecutionContext | None"] = ContextVar(
    "stackemic_job_read", default=None
)


def current_job_execution() -> "JobExecutionContext | None":
    """Return the durable job attempt that runs the current task, if any."""

    return _current_job.get()


@contextmanager
def use_job_execution(job: "JobExecutionContext") -> Iterator[None]:
    token = _current_job.set(job)
    try:
        yield
    finally:
        _current_job.reset(token)


class JobExecutionContext:
    """The only authority for durable application writes during one attempt."""

    def __init__(
        self,
        *,
        store: JobStore,
        claim: ClaimedJob,
        config: JobsConfig,
        runtime: Any = None,
        after_commit: Callable[[], None] | None = None,
    ) -> None:
        self._store = store
        self._claim = claim
        self._config = config
        self.runtime = runtime
        self._after_commit = after_commit
        self._enqueued_in_boundary = False
        self._boundary_lock = asyncio.Lock()
        self._finished = False
        self._checkpoint_sequence = claim.checkpoint_sequence
        self._lease_expires_at = claim.lease_expires_at

    @property
    def id(self) -> str:
        return self._claim.id

    @property
    def idempotency_key(self) -> str:
        return public_job_key(self._claim.idempotency_key)

    @property
    def origin_node(self) -> str | None:
        return self._claim.origin_node

    @property
    def card_id(self) -> str | None:
        """The graphics card that gives the ``gpu_memory_bytes`` of the job, or ``None``.

        It is ``None`` on a node without ``Network(capacity=...)`` or without a known card.
        """

        card_id: str | None = None if self.runtime is None else self.runtime.card_of(self._claim)
        return card_id

    def loaded(self, *, gpu_memory_bytes: int | None = None) -> None:
        """Tell that the graphics memory of the job is in use now.

        Until then, the node counts it beside the measured memory. Without a value, all of it is in
        use. It does nothing on a node without ``Network(capacity=...)``.
        """

        if self.runtime is not None:
            self.runtime.memory_loaded(self._claim, gpu_memory_bytes)

    @property
    def attempt(self) -> int:
        return self._claim.attempt

    @property
    def max_attempts(self) -> int:
        return self._claim.max_attempts

    @property
    def resume_checkpoint(self) -> JobCheckpointReceipt | None:
        return self._claim.resume_checkpoint

    @property
    def fence(self) -> str:
        raw = f"{self._claim.id}:{self._claim.attempt}:{self._claim.lease_token}"
        return hashlib.sha256(raw.encode()).hexdigest()

    @property
    def finished(self) -> bool:
        return self._finished

    @property
    def lease_expires_at(self) -> float:
        return self._lease_expires_at

    @property
    def boundary_open(self) -> bool:
        """True while a checkpoint, finish, or cancellation probe holds the job lock."""

        return self._boundary_lock.locked()

    def joins_boundary(self, call: str) -> bool:
        """Whether ``call`` joins the transaction of the boundary whose body runs now.

        Outside a boundary the answer is ``False``. A replayed boundary has no transaction, so it
        refuses the call.
        """

        boundary = _active_boundary.get()
        if boundary is None or boundary.job is not self or not boundary.open:
            return False
        if not boundary.apply:
            raise RuntimeError(
                f"{call} ran in a replayed boundary of durable job {self._claim.id}. "
                "The boundary already committed, so it has no transaction. Guard the "
                "call with `if checkpoint.apply:`."
            )
        return True

    def claim_for_child_enqueue(self) -> ClaimedJob:
        """Return the parent claim when ``jobs.enqueue()`` may write in the current boundary.

        A child job commits with the boundary transaction, so it is only valid in the
        body of an applied ``checkpoint()`` or ``finish()``.
        """

        boundary = _active_boundary.get()
        if boundary is not None and boundary.job is self and boundary.open:
            if boundary.apply:
                return self._claim
            raise RuntimeError(
                f"jobs.enqueue() ran in a replayed boundary of durable job {self._claim.id}. "
                "The boundary already committed, so it has no transaction. Guard the "
                "enqueue with `if checkpoint.apply:`."
            )
        if _active_read.get() is self:
            raise RuntimeError(
                f"jobs.enqueue() ran in self.job.read() of durable job {self._claim.id}, which "
                "only reads. Enqueue the child job in the body of "
                "`async with self.job.checkpoint(...)` or `async with self.job.finish(...)`."
            )
        raise RuntimeError(
            "jobs.enqueue() inside a durable job must run inside a boundary: call it in the "
            "body of `async with self.job.checkpoint(...)` or `async with "
            "self.job.finish(...)`, so that the child job commits with that boundary."
        )

    def note_child_enqueued(self) -> None:
        """Wake the workers after the current boundary commits its child job."""

        self._enqueued_in_boundary = True

    async def raise_if_cancelled(self) -> None:
        async with self._boundary_lock:
            await anyio.to_thread.run_sync(lambda: self._store.probe_cancellation(self._claim))

    async def heartbeat(self) -> None:
        async with self._boundary_lock:
            failure_count = 0
            while True:
                try:
                    self._lease_expires_at = await self._store.run_write(
                        lambda: self._store.heartbeat(
                            self._claim,
                            lease_seconds=self._config.lease_seconds,
                        )
                    )
                    return
                except JobStoreContended:
                    failure_count += 1
                    await self._wait_for_contention(failure_count)

    async def _acquire_boundary(self) -> Any:
        failure_count = 0
        while True:
            try:
                return self._store.acquire_boundary()
            except JobStoreContended:
                failure_count += 1
                await self._wait_for_contention(failure_count)

    async def _wait_for_contention(self, failure_count: int) -> None:
        remaining = self._lease_expires_at - time.time()
        if remaining <= 0:
            raise JobLeaseLost(f"Job {self._claim.id} lease expired during contention.")
        delay = contention_backoff_seconds(
            failure_count=failure_count,
            initial_seconds=self._config.contention_backoff_initial_seconds,
            maximum_seconds=self._config.contention_backoff_max_seconds,
        )
        await asyncio.sleep(min(delay, remaining))
        if time.time() >= self._lease_expires_at:
            raise JobLeaseLost(f"Job {self._claim.id} lease expired during contention.")

    @asynccontextmanager
    async def read(self) -> AsyncIterator[Any]:
        """Bind a read-only ``Session`` for the body, and record nothing.

        The body runs on every attempt: a read has no key, writes no checkpoint row, and
        takes no SQLite writer lock. SQLite refuses every write on its connection, an
        explicit ``Session.commit()`` raises ``JobProtocolError``, and ``jobs.enqueue()``
        raises ``RuntimeError``. Write in ``checkpoint()`` or ``finish()``.
        """

        if self._finished:
            raise JobProtocolError("The durable job already committed a terminal boundary.")
        read = await self._open_read()
        read_token = _active_read.set(self)
        boundary_token = _active_boundary.set(None)
        try:
            with (
                Session.use(read.session),
                use_managed_commit_controller(_ReadCommitController(read.session)),
            ):
                yield read.session
        finally:
            _active_boundary.reset(boundary_token)
            _active_read.reset(read_token)
            read.close()

    async def _open_read(self) -> Any:
        failure_count = 0
        while True:
            try:
                return self._store.open_read()
            except JobStoreContended:
                failure_count += 1
                await self._wait_for_contention(failure_count)

    @asynccontextmanager
    async def checkpoint(
        self,
        key: str,
        payload: Mapping[str, Any],
    ) -> AsyncIterator[JobCheckpointReceipt]:
        async with self._boundary(
            key=key,
            payload=payload,
            kind="checkpoint",
            outcome=None,
        ) as receipt:
            yield receipt

    @asynccontextmanager
    async def finish(
        self,
        outcome: JobOutcome,
        key: str,
        payload: Mapping[str, Any],
        error: Mapping[str, Any] | None = None,
    ) -> AsyncIterator[JobCheckpointReceipt]:
        async with self._boundary(
            key=key,
            payload=payload,
            kind="terminal",
            outcome=outcome,
            error=error,
        ) as receipt:
            yield receipt
        self._finished = True
        raise _JobFinished()

    @asynccontextmanager
    async def _boundary(
        self,
        *,
        key: str,
        payload: Mapping[str, Any],
        kind: str,
        outcome: JobOutcome | None,
        error: Mapping[str, Any] | None = None,
    ) -> AsyncIterator[JobCheckpointReceipt]:
        if self._finished:
            raise JobProtocolError("The durable job already committed a terminal boundary.")
        async with self._boundary_lock:
            boundary = await self._acquire_boundary()
            with boundary as session:
                plan = self._store.prepare_checkpoint(
                    session,
                    self._claim,
                    key=key,
                    payload=payload,
                    max_bytes=self._config.checkpoint_payload_max_bytes,
                    kind=kind,
                    outcome=outcome,
                    error=error,
                    expected_sequence=self._checkpoint_sequence,
                )
                active = _ActiveBoundary(job=self, apply=plan.apply)
                token = _active_boundary.set(active)
                try:
                    if not plan.apply:
                        with Session.use(None):
                            yield plan.receipt
                        return
                    controller = _BoundaryCommitController(session)
                    self._enqueued_in_boundary = False
                    with Session.use(session), use_managed_commit_controller(controller):
                        yield plan.receipt
                finally:
                    active.open = False
                    _active_boundary.reset(token)
                renewed_lease = self._store.commit_checkpoint(
                    session,
                    self._claim,
                    plan,
                    lease_seconds=self._config.lease_seconds,
                )
            self._checkpoint_sequence = plan.receipt.sequence
            if renewed_lease is not None:
                self._lease_expires_at = renewed_lease
            if self._enqueued_in_boundary:
                self._enqueued_in_boundary = False
                if self._after_commit is not None:
                    self._after_commit()


__all__ = ["JobExecutionContext"]
