from __future__ import annotations

import hashlib
import json
import math
import time
import uuid
from typing import Any, Callable, Collection, Mapping, TypeVar, cast

import anyio
from sqlalchemy import and_, delete, event, func, insert, or_, select, text, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import OperationalError

from stackemic.core.session.proxy import framework_statement
from stackemic.databases.sqlite_locks import database_owner

from .contention import JobStoreContended, is_job_store_contention
from .context import (
    CheckpointPlan,
    ClaimedJob,
    JobCancellationRequested,
    JobCheckpointConflict,
    JobCheckpointReceipt,
    JobHandle,
    JobIdempotencyConflict,
    JobLeaseLost,
    JobOutcome,
    JobStatus,
)
from .schema import JOB_ATTEMPTS_TABLE, JOB_CHECKPOINTS_TABLE, JOBS_TABLE
from .write_gate import JobWriteGate, job_write_gate

_T = TypeVar("_T")

# The states in which a job has ended; the retention sweep deletes only such jobs.
FINISHED_JOB_STATES = ("succeeded", "failed", "cancelled")


def _validate_strict_json(
    value: Any,
    *,
    label: str,
    active_containers: set[int] | None = None,
) -> None:
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if math.isfinite(value):
            return
        raise TypeError(f"{label} must contain only JSON-serializable values")
    if not isinstance(value, (list, Mapping)):
        raise TypeError(f"{label} must contain only JSON-serializable values")
    active = active_containers if active_containers is not None else set()
    identity = id(value)
    if identity in active:
        raise TypeError(f"{label} must contain only JSON-serializable values")
    active.add(identity)
    try:
        if isinstance(value, list):
            for item in value:
                _validate_strict_json(item, label=label, active_containers=active)
        else:
            for key, item in value.items():
                if not isinstance(key, str):
                    raise TypeError(f"{label} must contain only JSON-serializable values")
                _validate_strict_json(item, label=label, active_containers=active)
    finally:
        active.remove(identity)


def canonical_json(
    payload: Mapping[str, Any],
    *,
    label: str,
    max_bytes: int | None = None,
) -> tuple[str, str]:
    if not isinstance(payload, Mapping):
        raise TypeError(f"{label} must be a mapping")
    _validate_strict_json(payload, label=label)
    try:
        encoded = json.dumps(
            dict(payload),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise TypeError(f"{label} must contain only JSON-serializable values") from exc
    encoded_bytes = encoded.encode("utf-8")
    if max_bytes is not None and len(encoded_bytes) > max_bytes:
        raise ValueError(f"{label} exceeds {max_bytes} encoded bytes")
    return encoded, hashlib.sha256(encoded_bytes).hexdigest()


JOBS_PUBLISH_KEY = "stackemic.jobs.published"


def note_job_change(session: Any, job_id: Any, state: str, operation: Any) -> None:
    """Note a job state write in ``session``; the commit of that session publishes it on ``jobs``."""

    session.info.setdefault(JOBS_PUBLISH_KEY, []).append((str(job_id), state, str(operation)))


class _JobBoundary:
    def __init__(
        self,
        *,
        connection: Any,
        dbapi_connection: Any,
        previous_busy_timeout_ms: int,
        session: Any,
        gate: JobWriteGate,
    ) -> None:
        self._gate = gate
        self._connection = connection
        self._dbapi_connection = dbapi_connection
        self._previous_busy_timeout_ms = previous_busy_timeout_ms
        self._session = session

    def __enter__(self) -> Any:
        return self._session

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        del exc, traceback
        try:
            if exc_type is None:
                try:
                    self._session.commit()
                except BaseException as commit_error:
                    self._session.rollback()
                    if is_job_store_contention(commit_error):
                        raise JobStoreContended(
                            "Durable-job SQLite writer lock is contended during commit."
                        ) from commit_error
                    raise
            else:
                self._session.rollback()
        finally:
            self._session.close()
            try:
                _set_busy_timeout(
                    self._dbapi_connection,
                    self._previous_busy_timeout_ms,
                )
            except BaseException:
                self._connection.invalidate()
            finally:
                try:
                    self._connection.close()
                finally:
                    self._gate.release()


class _JobRead:
    """A session on a pooled connection that SQLite keeps read-only until it closes."""

    def __init__(self, *, connection: Any, dbapi_connection: Any, session: Any) -> None:
        self._connection = connection
        self._dbapi_connection = dbapi_connection
        self.session = session

    def close(self) -> None:
        try:
            self._session_close()
        finally:
            try:
                _set_query_only(self._dbapi_connection, False)
            except BaseException:
                # A connection that stays read-only must never serve another write.
                self._connection.invalidate()
            finally:
                self._connection.close()

    def _session_close(self) -> None:
        try:
            self.session.rollback()
        finally:
            self.session.close()


def _set_query_only(dbapi_connection: Any, enabled: bool) -> None:
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute(f"PRAGMA query_only={'ON' if enabled else 'OFF'}")
    finally:
        cursor.close()


def _get_busy_timeout(dbapi_connection: Any) -> int:
    cursor = dbapi_connection.cursor()
    try:
        row = cursor.execute("PRAGMA busy_timeout").fetchone()
        if row is None:
            raise RuntimeError("SQLite did not return its busy timeout")
        return int(row[0])
    finally:
        cursor.close()


def _set_busy_timeout(dbapi_connection: Any, milliseconds: int) -> None:
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute(f"PRAGMA busy_timeout={int(milliseconds)}")
    finally:
        cursor.close()


class JobStore:
    def __init__(
        self,
        *,
        application: str,
        engine: Any,
        session_factory: Any,
        sqlite_busy_timeout_seconds: float,
        node_id: str | None,
        live: Any | None = None,
    ) -> None:
        self.application = application
        self.node_id = node_id
        self._engine = engine
        self._session_factory = session_factory
        self._busy_timeout_ms = max(1, round(sqlite_busy_timeout_seconds * 1000))
        self._live = live
        # Called after each commit that changed jobs, with the new states of those jobs.
        self.on_committed: Callable[[frozenset[str]], None] | None = None
        if live is not None:
            # Each job state write notes its change in the session. The commit of that session,
            # whoever owns it, publishes the notes; a rollback drops them.
            event.listen(session_factory, "after_commit", self._publish_committed)
            event.listen(session_factory, "after_rollback", self._drop_noted)

    def _publish_committed(self, session: Any) -> None:
        changes = session.info.pop(JOBS_PUBLISH_KEY, None)
        if not changes:
            return
        if self._live is not None:
            for job_id, state, operation in changes:
                self._live.publish(
                    "jobs", key=job_id, data={"state": state, "operation": operation}
                )
        if self.on_committed is not None:
            self.on_committed(frozenset(state for _job_id, state, _operation in changes))

    @staticmethod
    def _drop_noted(session: Any) -> None:
        session.info.pop(JOBS_PUBLISH_KEY, None)

    @property
    def _write_gate(self) -> JobWriteGate:
        return job_write_gate(self._engine)

    async def run_write(self, operation: Callable[[], _T]) -> _T:
        """Run one synchronous job store write in a worker thread.

        The write first waits on the loop lock of the engine's write gate, so a write that
        waits for another one holds neither a worker thread nor a pooled connection.
        """

        async with self._write_gate.loop_lock():
            result: _T = await anyio.to_thread.run_sync(operation)
            return result

    def acquire_boundary(self) -> _JobBoundary:
        """Open one ``BEGIN IMMEDIATE`` transaction on a pooled connection.

        The engine's write gate admits one job store write at a time in this process, before
        the checkout: SQLite lets only one connection hold the writer lock, so the other job
        store writes wait without a connection. On an event loop thread the gate never waits.
        """

        gate = self._write_gate
        if not gate.acquire(self._busy_timeout_ms / 1000):
            raise JobStoreContended(
                "Durable-job SQLite writer lock is contended by another job store write."
            )
        try:
            return self._open_boundary(gate)
        except BaseException:
            gate.release()
            raise

    def _open_boundary(self, gate: JobWriteGate) -> _JobBoundary:
        try:
            connection = self._engine.connect()
        except Exception as exc:
            if is_job_store_contention(exc):
                raise JobStoreContended(
                    "Durable-job database connection pool is exhausted."
                ) from exc
            raise
        dbapi_connection = connection.connection.driver_connection
        previous_busy_timeout_ms = _get_busy_timeout(dbapi_connection)
        _set_busy_timeout(dbapi_connection, self._busy_timeout_ms)
        session = self._session_factory(bind=connection)
        try:
            with database_owner("durable job store", fallback=True):
                session.execute(text("BEGIN IMMEDIATE"))
        except OperationalError as exc:
            session.rollback()
            session.close()
            try:
                _set_busy_timeout(dbapi_connection, previous_busy_timeout_ms)
            finally:
                connection.close()
            if is_job_store_contention(exc):
                raise JobStoreContended("Durable-job SQLite writer lock is contended.") from exc
            raise
        except BaseException:
            session.rollback()
            session.close()
            try:
                _set_busy_timeout(dbapi_connection, previous_busy_timeout_ms)
            finally:
                connection.close()
            raise
        return _JobBoundary(
            connection=connection,
            dbapi_connection=dbapi_connection,
            previous_busy_timeout_ms=previous_busy_timeout_ms,
            session=session,
            gate=gate,
        )

    def open_read(self) -> _JobRead:
        """Open a session on a pooled connection that refuses every write.

        The read takes no write gate and no SQLite writer lock. SQLite refuses any
        statement that writes on the connection while the read is open.
        """

        try:
            connection = self._engine.connect()
        except Exception as exc:
            if is_job_store_contention(exc):
                raise JobStoreContended(
                    "Durable-job database connection pool is exhausted."
                ) from exc
            raise
        dbapi_connection = connection.connection.driver_connection
        try:
            _set_query_only(dbapi_connection, True)
        except BaseException:
            connection.invalidate()
            connection.close()
            raise
        return _JobRead(
            connection=connection,
            dbapi_connection=dbapi_connection,
            session=self._session_factory(bind=connection),
        )

    def enqueue(
        self,
        session: Any,
        *,
        operation: str,
        payload: Mapping[str, Any],
        idempotency_key: str,
        max_attempts: int,
        request_id: str | None,
        origin_node: str | None = None,
        dispatch_id: str | None = None,
        dispatch_generation: int | None = None,
        requirements: Mapping[str, Any] | None = None,
        now: float | None = None,
        framework: bool = False,
    ) -> JobHandle:
        """Insert one pending job in `session`.

        `framework=True` marks the statements as framework statements, so the enqueue of a
        Stackemic-owned job also runs in the transaction of a tenant request.
        """

        key = str(idempotency_key).strip()
        if not key:
            raise ValueError("idempotency_key must be a non-empty string")
        if len(key) > 255:
            raise ValueError("idempotency_key must be at most 255 characters")
        encoded, fingerprint = canonical_json(payload, label="job payload")
        existing = self._by_key(session, key, framework=framework)
        if existing is not None:
            return self._validate_duplicate(existing, operation, fingerprint)
        timestamp = float(time.time() if now is None else now)
        job_id = str(uuid.uuid4())
        mark = framework_statement if framework else (lambda statement: statement)
        result = session.execute(
            mark(
                sqlite_insert(JOBS_TABLE)
                .values(
                    id=job_id,
                    application=self.application,
                    operation=operation,
                    payload=encoded,
                    payload_fingerprint=fingerprint,
                    idempotency_key=key,
                    state="pending",
                    attempt=0,
                    max_attempts=int(max_attempts),
                    available_at=timestamp,
                    checkpoint_sequence=0,
                    request_id=request_id,
                    origin_node=origin_node,
                    dispatch_id=dispatch_id,
                    dispatch_generation=dispatch_generation,
                    requirements=(
                        canonical_json(requirements, label="job requirements")[0]
                        if requirements
                        else None
                    ),
                    created_at=timestamp,
                    updated_at=timestamp,
                )
                .on_conflict_do_nothing(index_elements=["application", "idempotency_key"])
            )
        )
        if result.rowcount != 1:
            existing = self._by_key(session, key, framework=framework)
            if existing is None:
                raise RuntimeError("job idempotency conflict did not resolve to a row")
            return self._validate_duplicate(existing, operation, fingerprint)
        note_job_change(session, job_id, "pending", operation)
        return JobHandle(job_id, operation, key, "pending", self.node_id, self.node_id)

    def has_waiting(self, session: Any, *, operation: str, key_prefix: str) -> bool:
        """Whether a job of ``operation`` whose key starts with ``key_prefix`` waits to start."""

        return (
            session.execute(
                select(JOBS_TABLE.c.id)
                .where(
                    JOBS_TABLE.c.application == self.application,
                    JOBS_TABLE.c.state.in_(("pending", "retry")),
                    JOBS_TABLE.c.operation == operation,
                    JOBS_TABLE.c.idempotency_key.startswith(key_prefix, autoescape=True),
                )
                .limit(1)
            ).first()
            is not None
        )

    def claim(
        self,
        *,
        worker_id: str,
        lease_seconds: float,
        now: float | None = None,
        running_limits: Mapping[str, int] | None = None,
    ) -> ClaimedJob | None:
        """Claim the oldest available job.

        `running_limits` maps an operation to the most jobs of it that may hold a live lease
        at once; an operation at its limit is skipped until one of its jobs ends. The claim
        reads its candidate with `claim_candidate`, without the SQLite writer lock, and takes
        the lock only for `claim_from`. A poll that finds no job takes no writer lock.
        """

        timestamp = float(time.time() if now is None else now)
        limits = running_limits or {}
        while True:
            candidate = self.claim_candidate(limits, timestamp)
            if candidate is None:
                return None
            claimed = self.claim_from(
                candidate,
                worker_id=worker_id,
                lease_seconds=lease_seconds,
                now=timestamp,
                running_limits=limits,
            )
            if claimed is not None:
                return claimed

    def claim_candidate(
        self,
        running_limits: Mapping[str, int],
        timestamp: float,
        *,
        exclude: Collection[str] = (),
    ) -> Mapping[str, Any] | None:
        """The oldest claimable job, read without the SQLite writer lock.

        A thread that stops during this read blocks no writer. Another writer can change the
        row after the read: `claim_from` checks it again in its conditional write. A job in
        `exclude` (an attempt still runs in this process) is skipped.
        """

        try:
            session = self._session_factory()
            try:
                saturated = self._saturated_operations(session, running_limits, timestamp)
                row = (
                    session.execute(
                        select(JOBS_TABLE)
                        .where(
                            *self._claimable(timestamp, saturated),
                            JOBS_TABLE.c.id.not_in(list(exclude)),
                        )
                        .order_by(JOBS_TABLE.c.available_at, JOBS_TABLE.c.created_at)
                        .limit(1)
                    )
                    .mappings()
                    .first()
                )
                return dict(row) if row is not None else None
            finally:
                session.close()
        except Exception as exc:
            if is_job_store_contention(exc):
                raise JobStoreContended(
                    "Durable-job claim read could not get a connection."
                ) from exc
            raise

    def claim_from(
        self,
        candidate: Mapping[str, Any],
        *,
        worker_id: str,
        lease_seconds: float,
        now: float | None = None,
        running_limits: Mapping[str, int] | None = None,
    ) -> ClaimedJob | None:
        """Claim `candidate`, a row that `claim_candidate` read, under the SQLite writer lock.

        The lock covers only the conditional UPDATE of the job and the INSERT of its attempt.
        The UPDATE matches only when the row is unchanged since the read and the operation is
        still below its running limit; otherwise nothing is written and the result is None, so
        the caller reads again. A candidate whose lease expired after its last attempt, or with
        a cancellation request, ends failed or cancelled here, and the result is None too.
        """

        timestamp = float(time.time() if now is None else now)
        limits = running_limits or {}
        expired = candidate["state"] == "running"
        cancelled = expired and candidate["cancel_requested_at"] is not None
        unchanged = self._unchanged(candidate)
        if expired:
            unchanged = (*unchanged, JOBS_TABLE.c.lease_expires_at <= timestamp)
        with self.acquire_boundary() as session:
            if expired and (
                cancelled or int(candidate["attempt"]) >= int(candidate["max_attempts"])
            ):
                error_type = "JobCancellationRequested" if cancelled else "JobLeaseExpired"
                error_message = (
                    str(candidate["cancel_reason"] or "Durable job cancellation was requested.")[
                        :2048
                    ]
                    if cancelled
                    else "Worker lease expired before attempt completion."
                )
                result = session.execute(
                    update(JOBS_TABLE)
                    .where(*unchanged)
                    .values(
                        state="cancelled" if cancelled else "failed",
                        completed_at=timestamp,
                        updated_at=timestamp,
                        lease_owner=None,
                        lease_token=None,
                        lease_expires_at=None,
                        last_error_type=error_type,
                        last_error_message=error_message,
                    )
                )
                if result.rowcount == 1:
                    self._close_expired_attempt(session, candidate, timestamp)
                    note_job_change(
                        session,
                        candidate["id"],
                        "cancelled" if cancelled else "failed",
                        candidate["operation"],
                    )
                return None
            token = str(uuid.uuid4())
            next_attempt = int(candidate["attempt"]) + 1
            result = session.execute(
                update(JOBS_TABLE)
                .where(
                    *unchanged,
                    JOBS_TABLE.c.available_at <= timestamp,
                    *self._below_running_limit(str(candidate["operation"]), limits, timestamp),
                )
                .values(
                    state="running",
                    attempt=next_attempt,
                    lease_owner=worker_id,
                    lease_token=token,
                    lease_expires_at=timestamp + lease_seconds,
                    started_at=timestamp,
                    updated_at=timestamp,
                    last_error_type=None,
                    last_error_message=None,
                )
            )
            if result.rowcount != 1:
                return None
            if expired:
                self._close_expired_attempt(session, candidate, timestamp)
            note_job_change(session, candidate["id"], "running", candidate["operation"])
            session.execute(
                insert(JOB_ATTEMPTS_TABLE).values(
                    id=str(uuid.uuid4()),
                    job_id=candidate["id"],
                    attempt=next_attempt,
                    worker_id=worker_id,
                    lease_token=token,
                    state="running",
                    started_at=timestamp,
                    last_heartbeat_at=timestamp,
                    last_checkpoint_sequence=int(candidate["checkpoint_sequence"] or 0),
                )
            )
        # The new lease fences the checkpoints of the job, so this read needs no lock.
        resume = self._read_latest_checkpoint(candidate)
        return ClaimedJob(
            id=str(candidate["id"]),
            operation=str(candidate["operation"]),
            payload=json.loads(str(candidate["payload"])),
            idempotency_key=str(candidate["idempotency_key"]),
            attempt=next_attempt,
            max_attempts=int(candidate["max_attempts"]),
            request_id=candidate["request_id"],
            worker_id=worker_id,
            lease_token=token,
            lease_expires_at=timestamp + lease_seconds,
            checkpoint_sequence=int(candidate["checkpoint_sequence"] or 0),
            resume_checkpoint=resume,
            origin_node=candidate["origin_node"],
            dispatch_id=candidate["dispatch_id"],
            dispatch_generation=candidate["dispatch_generation"],
            requirements=json.loads(candidate["requirements"] or "{}"),
        )

    def _unchanged(self, candidate: Mapping[str, Any]) -> tuple[Any, ...]:
        """Match the job row only while it is as `claim_candidate` read it."""

        def same(column: Any, value: Any) -> Any:
            return column.is_(None) if value is None else column == value

        return (
            JOBS_TABLE.c.id == candidate["id"],
            JOBS_TABLE.c.application == self.application,
            JOBS_TABLE.c.state == candidate["state"],
            JOBS_TABLE.c.attempt == candidate["attempt"],
            same(JOBS_TABLE.c.lease_token, candidate["lease_token"]),
            same(JOBS_TABLE.c.checkpoint_sequence, candidate["checkpoint_sequence"]),
            same(JOBS_TABLE.c.cancel_requested_at, candidate["cancel_requested_at"]),
        )

    def _below_running_limit(
        self, operation: str, running_limits: Mapping[str, int], timestamp: float
    ) -> tuple[Any, ...]:
        limit = running_limits.get(operation)
        if limit is None:
            return ()
        running = (
            select(func.count())
            .select_from(JOBS_TABLE)
            .where(
                JOBS_TABLE.c.application == self.application,
                JOBS_TABLE.c.state == "running",
                JOBS_TABLE.c.lease_expires_at > timestamp,
                JOBS_TABLE.c.operation == operation,
            )
            .scalar_subquery()
        )
        return (running < limit,)

    def _read_latest_checkpoint(self, candidate: Mapping[str, Any]) -> JobCheckpointReceipt | None:
        if candidate["checkpoint_id"] is None:
            return None
        session = self._session_factory()
        try:
            return self._latest_checkpoint(session, candidate)
        finally:
            session.close()

    def _claimable(self, timestamp: float, saturated: list[str]) -> tuple[Any, ...]:
        return (
            JOBS_TABLE.c.application == self.application,
            JOBS_TABLE.c.available_at <= timestamp,
            or_(
                JOBS_TABLE.c.state.in_(("pending", "retry")),
                and_(
                    JOBS_TABLE.c.state == "running",
                    JOBS_TABLE.c.lease_expires_at <= timestamp,
                ),
            ),
            JOBS_TABLE.c.operation.not_in(saturated),
        )

    def _saturated_operations(
        self, session: Any, running_limits: Mapping[str, int], timestamp: float
    ) -> list[str]:
        """Operations whose jobs with a live lease already reach their running limit."""

        if not running_limits:
            return []
        rows = session.execute(
            select(JOBS_TABLE.c.operation, func.count())
            .where(
                JOBS_TABLE.c.application == self.application,
                JOBS_TABLE.c.state == "running",
                JOBS_TABLE.c.lease_expires_at > timestamp,
                JOBS_TABLE.c.operation.in_(list(running_limits)),
            )
            .group_by(JOBS_TABLE.c.operation)
        ).all()
        return sorted(
            operation for operation, running in rows if running >= running_limits[operation]
        )

    def heartbeat(
        self,
        claim: ClaimedJob,
        *,
        lease_seconds: float,
        now: float | None = None,
    ) -> float:
        timestamp = float(time.time() if now is None else now)
        with self.acquire_boundary() as session:
            row = self._require_live_fence(session, claim, timestamp)
            self._raise_if_cancelled(row)
            result = session.execute(
                update(JOBS_TABLE)
                .where(*self._fence(claim, timestamp))
                .values(
                    lease_expires_at=timestamp + lease_seconds,
                    updated_at=timestamp,
                )
            )
            if result.rowcount != 1:
                raise JobLeaseLost(f"Job {claim.id} lease was lost.")
            session.execute(
                update(JOB_ATTEMPTS_TABLE)
                .where(*self._attempt_fence(claim))
                .values(last_heartbeat_at=timestamp)
            )
        return timestamp + lease_seconds

    def probe_cancellation(self, claim: ClaimedJob, *, now: float | None = None) -> None:
        timestamp = float(time.time() if now is None else now)
        session = self._session_factory()
        try:
            row = self._require_live_fence(session, claim, timestamp)
            self._raise_if_cancelled(row)
        finally:
            session.close()

    def prepare_checkpoint(
        self,
        session: Any,
        claim: ClaimedJob,
        *,
        key: str,
        payload: Mapping[str, Any],
        max_bytes: int,
        kind: str = "checkpoint",
        outcome: JobOutcome | None = None,
        error: Mapping[str, Any] | None = None,
        expected_sequence: int | None = None,
        now: float | None = None,
    ) -> CheckpointPlan:
        timestamp = float(time.time() if now is None else now)
        checkpoint_key = str(key).strip()
        if not checkpoint_key or len(checkpoint_key) > 255:
            raise ValueError("checkpoint key must be 1-255 characters")
        if kind not in {"checkpoint", "terminal"}:
            raise ValueError("checkpoint kind must be checkpoint or terminal")
        if kind == "terminal" and outcome not in {"succeeded", "cancelled", "failed"}:
            raise ValueError("terminal checkpoints require an outcome")
        encoded, fingerprint = canonical_json(
            payload,
            label="checkpoint payload",
            max_bytes=max_bytes,
        )
        if error is not None:
            canonical_json(error, label="terminal error", max_bytes=max_bytes)
        row = self._require_live_fence(session, claim, timestamp)
        expected = (
            claim.checkpoint_sequence if expected_sequence is None else int(expected_sequence)
        )
        if int(row["checkpoint_sequence"] or 0) != expected:
            raise JobLeaseLost(f"Job {claim.id} checkpoint sequence was lost.")
        if kind != "terminal" or outcome != "cancelled":
            self._raise_if_cancelled(row)
        duplicate = (
            session.execute(
                select(JOB_CHECKPOINTS_TABLE).where(
                    JOB_CHECKPOINTS_TABLE.c.job_id == claim.id,
                    JOB_CHECKPOINTS_TABLE.c.key == checkpoint_key,
                )
            )
            .mappings()
            .first()
        )
        if duplicate is not None:
            if (
                duplicate["payload_fingerprint"] != fingerprint
                or duplicate["kind"] != kind
                or duplicate["outcome"] != outcome
            ):
                raise JobCheckpointConflict(
                    f"Checkpoint key {checkpoint_key!r} is already immutable."
                )
            receipt = self._receipt(duplicate).duplicate()
            return CheckpointPlan(receipt, encoded, fingerprint, False, error)
        sequence = expected + 1
        receipt = JobCheckpointReceipt(
            id=str(uuid.uuid4()),
            job_id=claim.id,
            sequence=sequence,
            key=checkpoint_key,
            payload=dict(payload),
            attempt=claim.attempt,
            created_at=timestamp,
            kind=kind,  # type: ignore[arg-type]
            outcome=outcome,
        )
        return CheckpointPlan(receipt, encoded, fingerprint, True, error)

    def commit_checkpoint(
        self,
        session: Any,
        claim: ClaimedJob,
        plan: CheckpointPlan,
        *,
        lease_seconds: float,
        now: float | None = None,
    ) -> float | None:
        if not plan.apply:
            raise RuntimeError("duplicate checkpoints cannot be committed")
        receipt = plan.receipt
        session.flush()
        timestamp = float(time.time() if now is None else now)
        self._require_live_fence(session, claim, timestamp)
        session.execute(
            insert(JOB_CHECKPOINTS_TABLE).values(
                id=receipt.id,
                job_id=claim.id,
                sequence=receipt.sequence,
                key=receipt.key,
                kind=receipt.kind,
                outcome=receipt.outcome,
                payload=plan.encoded_payload,
                payload_fingerprint=plan.payload_fingerprint,
                attempt=claim.attempt,
                lease_owner=claim.worker_id,
                lease_token=claim.lease_token,
                created_at=receipt.created_at,
            )
        )
        values: dict[str, Any] = {
            "checkpoint_sequence": receipt.sequence,
            "checkpoint_id": receipt.id,
            "checkpointed_at": timestamp,
            "updated_at": timestamp,
            "lease_expires_at": timestamp + lease_seconds,
        }
        if receipt.kind == "terminal":
            values.update(
                state=receipt.outcome,
                completed_at=timestamp,
                lease_owner=None,
                lease_token=None,
                lease_expires_at=None,
            )
            if plan.error is not None:
                values.update(
                    last_error_type=str(plan.error.get("type", "JobFailure"))[:255],
                    last_error_message=str(plan.error.get("message", ""))[:2048],
                )
        result = session.execute(
            update(JOBS_TABLE)
            .where(
                *self._fence(claim, timestamp),
                JOBS_TABLE.c.checkpoint_sequence == receipt.sequence - 1,
            )
            .values(**values)
        )
        if result.rowcount != 1:
            raise JobLeaseLost(f"Job {claim.id} checkpoint fence was lost.")
        attempt_values: dict[str, Any] = {
            "last_checkpoint_sequence": receipt.sequence,
            "last_heartbeat_at": timestamp,
        }
        if receipt.kind == "terminal":
            attempt_values.update(state=receipt.outcome, completed_at=timestamp)
        attempt_result = session.execute(
            update(JOB_ATTEMPTS_TABLE).where(*self._attempt_fence(claim)).values(**attempt_values)
        )
        if attempt_result.rowcount != 1:
            raise JobLeaseLost(f"Job {claim.id} attempt fence was lost.")
        if receipt.kind == "terminal":
            if receipt.outcome is None:
                raise ValueError("A terminal receipt needs an outcome.")
            note_job_change(session, claim.id, receipt.outcome, claim.operation)
        return None if receipt.kind == "terminal" else timestamp + lease_seconds

    def fail(
        self,
        claim: ClaimedJob,
        error: BaseException,
        *,
        retry_delay_seconds: float,
        now: float | None = None,
        force_terminal: bool = False,
    ) -> str:
        timestamp = float(time.time() if now is None else now)
        try:
            with self.acquire_boundary() as session:
                row = self._require_live_fence(session, claim, timestamp)
                cancelled = row["cancel_requested_at"] is not None
                terminal = force_terminal or claim.attempt >= claim.max_attempts
                state = "cancelled" if cancelled else ("failed" if terminal else "retry")
                available_at = timestamp + retry_delay_seconds * (2 ** (claim.attempt - 1))
                error_type = type(error).__name__[:255]
                error_message = str(error)[:2048]
                result = session.execute(
                    update(JOBS_TABLE)
                    .where(*self._fence(claim, timestamp))
                    .values(
                        state=state,
                        available_at=available_at,
                        updated_at=timestamp,
                        completed_at=(timestamp if state in {"failed", "cancelled"} else None),
                        lease_owner=None,
                        lease_token=None,
                        lease_expires_at=None,
                        last_error_type=error_type,
                        last_error_message=error_message,
                    )
                )
                if result.rowcount != 1:
                    return "lease_lost"
                note_job_change(session, claim.id, state, claim.operation)
                session.execute(
                    update(JOB_ATTEMPTS_TABLE)
                    .where(*self._attempt_fence(claim))
                    .values(
                        state=state,
                        completed_at=timestamp,
                        error_type=error_type,
                        error_message=error_message,
                    )
                )
                return state
        except JobLeaseLost:
            return "lease_lost"

    def cancel(
        self,
        job_id: str,
        *,
        reason: str | None = None,
        session: Any | None = None,
        now: float | None = None,
    ) -> JobStatus | None:
        timestamp = float(time.time() if now is None else now)
        if session is not None:
            return self._cancel_in_session(
                session,
                job_id=job_id,
                reason=reason,
                timestamp=timestamp,
            )
        with self.acquire_boundary() as db:
            return self._cancel_in_session(
                db,
                job_id=job_id,
                reason=reason,
                timestamp=timestamp,
            )

    def _cancel_in_session(
        self,
        session: Any,
        *,
        job_id: str,
        reason: str | None,
        timestamp: float,
    ) -> JobStatus | None:
        row = self._row(session, job_id)
        if row is None:
            return None
        if row["state"] in {"succeeded", "failed", "cancelled"}:
            return self._status(session, row)
        if row["state"] in {"pending", "retry"}:
            session.execute(
                update(JOBS_TABLE)
                .where(
                    JOBS_TABLE.c.id == job_id,
                    JOBS_TABLE.c.application == self.application,
                    JOBS_TABLE.c.state.in_(("pending", "retry")),
                )
                .values(
                    state="cancelled",
                    cancel_requested_at=timestamp,
                    cancel_reason=reason,
                    completed_at=timestamp,
                    updated_at=timestamp,
                )
            )
            note_job_change(session, job_id, "cancelled", row["operation"])
        elif row["cancel_requested_at"] is None:
            session.execute(
                update(JOBS_TABLE)
                .where(
                    JOBS_TABLE.c.id == job_id,
                    JOBS_TABLE.c.application == self.application,
                    JOBS_TABLE.c.state == "running",
                    JOBS_TABLE.c.cancel_requested_at.is_(None),
                )
                .values(
                    cancel_requested_at=timestamp,
                    cancel_reason=reason,
                    updated_at=timestamp,
                )
            )
        refreshed = self._row(session, job_id)
        return self._status(session, refreshed) if refreshed is not None else None

    def routed_pending_report(self) -> list[Mapping[str, Any]]:
        """Local jobs pulled from an origin whose final state has not been reported yet."""

        session = self._session_factory()
        try:
            return [
                {**row, "result": self.terminal_payload(session, row["checkpoint_id"])}
                for row in session.execute(
                    select(JOBS_TABLE)
                    .where(
                        JOBS_TABLE.c.application == self.application,
                        JOBS_TABLE.c.origin_node.is_not(None),
                        or_(
                            JOBS_TABLE.c.reported_state.is_(None),
                            JOBS_TABLE.c.reported_state.not_in(FINISHED_JOB_STATES),
                        ),
                    )
                    .order_by(JOBS_TABLE.c.created_at)
                )
                .mappings()
                .all()
            ]
        finally:
            session.close()

    def set_reported_state(self, job_id: str, state: str) -> None:
        with self.acquire_boundary() as session:
            session.execute(
                update(JOBS_TABLE)
                .where(JOBS_TABLE.c.id == job_id, JOBS_TABLE.c.application == self.application)
                .values(reported_state=state)
            )

    def finished_jobs(self, *, cutoff: float, limit: int) -> Any:
        """Select the IDs of at most ``limit`` jobs that the retention sweep may delete.

        A job qualifies when it is finished and both its ``available_at`` and its
        ``completed_at`` are older than ``cutoff``. A finished job became available before it
        ended, so ``ix_stackemic_jobs_claimable`` searches the ``available_at`` range and
        ``completed_at`` only filters it. A job pulled from another node stays until its final
        state is reported to that node.
        """

        return (
            select(JOBS_TABLE.c.id)
            .where(
                JOBS_TABLE.c.application == self.application,
                JOBS_TABLE.c.state.in_(FINISHED_JOB_STATES),
                JOBS_TABLE.c.available_at < cutoff,
                JOBS_TABLE.c.completed_at < cutoff,
                or_(
                    JOBS_TABLE.c.origin_node.is_(None),
                    JOBS_TABLE.c.reported_state.in_(FINISHED_JOB_STATES),
                ),
            )
            .limit(limit)
        )

    def delete_finished(self, *, cutoff: float, limit: int) -> int:
        """Delete one batch of finished jobs with their attempts and checkpoints; return how many.

        One batch is one write transaction, so the SQLite writer lock is held for at most
        ``limit`` jobs. The child rows are deleted by statement first, so the result does not
        depend on ``PRAGMA foreign_keys``.
        """

        with self.acquire_boundary() as session:
            ids = list(session.execute(self.finished_jobs(cutoff=cutoff, limit=limit)).scalars())
            if not ids:
                return 0
            session.execute(
                delete(JOB_CHECKPOINTS_TABLE).where(JOB_CHECKPOINTS_TABLE.c.job_id.in_(ids))
            )
            session.execute(delete(JOB_ATTEMPTS_TABLE).where(JOB_ATTEMPTS_TABLE.c.job_id.in_(ids)))
            session.execute(delete(JOBS_TABLE).where(JOBS_TABLE.c.id.in_(ids)))
            return len(ids)

    def get(self, job_id: str, *, session: Any | None = None) -> JobStatus | None:
        if session is not None:
            row = self._row(session, job_id)
            return self._status(session, row) if row is not None else None
        session = self._session_factory()
        try:
            row = self._row(session, job_id)
            return self._status(session, row) if row is not None else None
        finally:
            session.close()

    def release(
        self,
        claim: ClaimedJob,
        *,
        now: float | None = None,
    ) -> str:
        return self.fail(
            claim,
            RuntimeError("Worker shutdown interrupted the attempt."),
            retry_delay_seconds=0,
            now=now,
        )

    def _row(self, session: Any, job_id: str) -> Mapping[str, Any] | None:
        return cast(
            Mapping[str, Any] | None,
            session.execute(
                select(JOBS_TABLE).where(
                    JOBS_TABLE.c.id == job_id,
                    JOBS_TABLE.c.application == self.application,
                )
            )
            .mappings()
            .first(),
        )

    def _by_key(
        self, session: Any, key: str, *, framework: bool = False
    ) -> Mapping[str, Any] | None:
        statement = select(JOBS_TABLE).where(
            JOBS_TABLE.c.application == self.application,
            JOBS_TABLE.c.idempotency_key == key,
        )
        return cast(
            Mapping[str, Any] | None,
            session.execute(framework_statement(statement) if framework else statement)
            .mappings()
            .first(),
        )

    def _latest_checkpoint(
        self, session: Any, row: Mapping[str, Any]
    ) -> JobCheckpointReceipt | None:
        checkpoint_id = row["checkpoint_id"]
        if checkpoint_id is None:
            return None
        checkpoint = (
            session.execute(
                select(JOB_CHECKPOINTS_TABLE).where(JOB_CHECKPOINTS_TABLE.c.id == checkpoint_id)
            )
            .mappings()
            .first()
        )
        return self._receipt(checkpoint) if checkpoint is not None else None

    def _require_live_fence(
        self, session: Any, claim: ClaimedJob, timestamp: float
    ) -> Mapping[str, Any]:
        row = (
            session.execute(select(JOBS_TABLE).where(*self._fence(claim, timestamp)))
            .mappings()
            .first()
        )
        if row is None:
            raise JobLeaseLost(f"Job {claim.id} lease was lost.")
        return cast(Mapping[str, Any], row)

    @staticmethod
    def _raise_if_cancelled(row: Mapping[str, Any]) -> None:
        if row["cancel_requested_at"] is not None:
            raise JobCancellationRequested(row["cancel_reason"])

    def _fence(self, claim: ClaimedJob, timestamp: float) -> tuple[Any, ...]:
        return (
            JOBS_TABLE.c.id == claim.id,
            JOBS_TABLE.c.application == self.application,
            JOBS_TABLE.c.state == "running",
            JOBS_TABLE.c.attempt == claim.attempt,
            JOBS_TABLE.c.lease_owner == claim.worker_id,
            JOBS_TABLE.c.lease_token == claim.lease_token,
            JOBS_TABLE.c.lease_expires_at > timestamp,
        )

    @staticmethod
    def _attempt_fence(claim: ClaimedJob) -> tuple[Any, ...]:
        return (
            JOB_ATTEMPTS_TABLE.c.job_id == claim.id,
            JOB_ATTEMPTS_TABLE.c.attempt == claim.attempt,
            JOB_ATTEMPTS_TABLE.c.worker_id == claim.worker_id,
            JOB_ATTEMPTS_TABLE.c.lease_token == claim.lease_token,
            JOB_ATTEMPTS_TABLE.c.state == "running",
        )

    @staticmethod
    def _close_expired_attempt(
        session: Any, candidate: Mapping[str, Any], timestamp: float
    ) -> None:
        cancelled = candidate["cancel_requested_at"] is not None
        error_type = "JobCancellationRequested" if cancelled else "JobLeaseExpired"
        error_message = (
            str(candidate["cancel_reason"] or "Durable job cancellation was requested.")[:2048]
            if cancelled
            else "Worker lease expired before attempt completion."
        )
        session.execute(
            update(JOB_ATTEMPTS_TABLE)
            .where(
                JOB_ATTEMPTS_TABLE.c.job_id == candidate["id"],
                JOB_ATTEMPTS_TABLE.c.attempt == candidate["attempt"],
                JOB_ATTEMPTS_TABLE.c.lease_token == candidate["lease_token"],
                JOB_ATTEMPTS_TABLE.c.state == "running",
            )
            .values(
                state="cancelled" if cancelled else "failed",
                completed_at=timestamp,
                error_type=error_type,
                error_message=error_message,
            )
        )

    def _validate_duplicate(
        self, existing: Mapping[str, Any], operation: str, fingerprint: str
    ) -> JobHandle:
        if existing["operation"] != operation or existing["payload_fingerprint"] != fingerprint:
            raise JobIdempotencyConflict(
                "idempotency_key is already reserved for different job work"
            )
        return JobHandle(
            str(existing["id"]),
            str(existing["operation"]),
            str(existing["idempotency_key"]),
            str(existing["state"]),  # type: ignore[arg-type]
            self.node_id,
            self.node_id,
        )

    @staticmethod
    def _receipt(row: Mapping[str, Any]) -> JobCheckpointReceipt:
        return JobCheckpointReceipt(
            id=str(row["id"]),
            job_id=str(row["job_id"]),
            sequence=int(row["sequence"]),
            key=str(row["key"]),
            payload=json.loads(str(row["payload"])),
            attempt=int(row["attempt"]),
            created_at=float(row["created_at"]),
            kind=str(row["kind"]),  # type: ignore[arg-type]
            outcome=row["outcome"],
        )

    def terminal_payload(self, session: Any, checkpoint_id: str | None) -> str | None:
        """The raw payload text of the terminal checkpoint ``checkpoint_id``, or ``None``."""

        if checkpoint_id is None:
            return None
        payload = session.execute(
            select(JOB_CHECKPOINTS_TABLE.c.payload).where(
                JOB_CHECKPOINTS_TABLE.c.id == checkpoint_id,
                JOB_CHECKPOINTS_TABLE.c.kind == "terminal",
            )
        ).scalar_one_or_none()
        return None if payload is None else str(payload)

    def _status(self, session: Any, row: Mapping[str, Any]) -> JobStatus:
        result = None
        if row["state"] in {"succeeded", "failed", "cancelled"}:
            payload = self.terminal_payload(session, row["checkpoint_id"])
            if payload is not None:
                result = json.loads(payload)
        return JobStatus(
            id=str(row["id"]),
            operation=str(row["operation"]),
            idempotency_key=str(row["idempotency_key"]),
            state=str(row["state"]),  # type: ignore[arg-type]
            attempt=int(row["attempt"]),
            max_attempts=int(row["max_attempts"]),
            checkpoint_sequence=int(row["checkpoint_sequence"] or 0),
            checkpoint_id=row["checkpoint_id"],
            checkpointed_at=row["checkpointed_at"],
            lease_expires_at=row["lease_expires_at"],
            cancel_requested_at=row["cancel_requested_at"],
            cancel_reason=row["cancel_reason"],
            request_id=row["request_id"],
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
            started_at=row["started_at"],
            completed_at=row["completed_at"],
            last_error_type=row["last_error_type"],
            last_error_message=row["last_error_message"],
            node_id=self.node_id,
            result=result,
            origin_node=row["origin_node"] or self.node_id,
        )


__all__ = ["JobStore", "canonical_json"]
