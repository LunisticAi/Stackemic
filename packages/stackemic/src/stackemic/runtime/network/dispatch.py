"""Origin-side storage for routed jobs and the runner-side client that pulls them."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import time
import uuid
from typing import TYPE_CHECKING, Any, Callable, Collection, Mapping, Sequence, TypeVar, cast

import anyio
from sqlalchemy import String, delete, func, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from stackemic.core.identity.tenancy import current_tenant
from stackemic.mesh import NetworkError, PeerUnavailableError, ProtocolError
from stackemic.mesh.admission import (
    MAX_PRIORITY_SECONDS,
    JobAdmission,
    JobOffer,
    ReleaseOutcome,
)
from stackemic.mesh.certificates import canonical_bytes
from stackemic.mesh.config import NodeView
from stackemic.mesh.resources import JobDemand
from stackemic.mesh.routing import Decision, RoutingStrategy, decide, most_room
from stackemic.mesh.schema import JOB_DISPATCH_TABLE
from stackemic.runtime.jobs.contention import JobStoreContended, contention_backoff_seconds
from stackemic.runtime.jobs.context import (
    JobHandle,
    JobIdempotencyConflict,
    JobMove,
    JobState,
    JobStatus,
)
from stackemic.runtime.jobs.store import JobStore, canonical_json, note_job_change

from .rpc import request

if TYPE_CHECKING:
    from .runtime import NetworkRuntime

logger = logging.getLogger("stackemic.network")

_T = TypeVar("_T")

TABLE = JOB_DISPATCH_TABLE
TERMINAL = frozenset({"succeeded", "failed", "cancelled"})
LIVE = frozenset({"claimed", "running"})
_RETRY_BUDGET_SECONDS = 2.0
# The most offers an origin answers to one offer request.
OFFER_LIMIT = 8
# The queued summary in the member record names at most this many queues, each count capped.
MAX_QUEUED_QUEUES = 64
MAX_QUEUED_COUNT = 10_000
MAX_RENEW_ITEMS = 1024
# The most operation IDs a runner may send in one offer or claim request.
MAX_RUNNER_OPERATIONS = 1024
# The refused jobs a runner remembers, and the longest it waits before it accepts a refused job
# as an offer again.
MAX_REFUSALS = 1024
# The most jobs a runner may send in the ``skip`` list of one offer request: all that it remembers.
MAX_OFFER_SKIP = MAX_REFUSALS
REFUSAL_BACKOFF_MAX_SECONDS = 60.0
REFUSAL_BACKOFF_BASE_SECONDS = 1.0
# A remote origin that failed, or offered only jobs that this runner did not take, is asked again
# after this wait, which doubles for each failure up to the maximum.
REMOTE_RETRY_SECONDS = 1.0
REMOTE_RETRY_MAX_SECONDS = 30.0
# A runner leaves a job this long, once, for a node with a clearly higher score.
WAIT_SECONDS = 0.5
# How long the end of a wait is remembered, so that a job waits only once.
WAIT_KEPT_SECONDS = 60.0
# ``session.info`` key that ``DispatchStore`` sets when a write changes the queued rows, so that the
# commit tells the network. The value is ``True`` when a job became claimable.
QUEUED_CHANGED_KEY = "stackemic.network.queued_changed"


def _note_queued_change(session: Any, *, new_work: bool) -> None:
    """Tell the commit of ``session`` that queued rows changed.

    ``new_work`` is true when a job became claimable for a runner: an enqueue, a move, or a requeue
    of an expired claim. A commit with several changes signals new work when one of them added work.
    """

    session.info[QUEUED_CHANGED_KEY] = bool(session.info.get(QUEUED_CHANGED_KEY)) or new_work


def _labels_met(labels: Collection[str]) -> Any:
    """The SQL condition that every label a job requires is in ``labels``."""

    required = func.json_each(TABLE.c.requirements, "$.labels").table_valued("value")
    return ~(
        select(required.c.value)
        .where(required.c.value.not_in(sorted(labels)))
        .correlate(TABLE)
        .exists()
    )


class DispatchStore:
    """Dispatch rows for jobs routed to other nodes.

    A dispatch row has at most one live claim, identified by ``generation``. A runner
    holding an older generation can never change the row. Each write that changes the state a
    client reads (``queued`` and ``claimed`` read as ``pending``) is noted for the ``jobs`` topic.
    """

    def __init__(
        self,
        *,
        engine: Any,
        session_factory: Any,
        application: str,
        node_id: str,
        claim_lease_seconds: float,
        sqlite_busy_timeout_seconds: float = 0.05,
    ) -> None:
        self.application = application
        self.node_id = node_id
        self.claim_lease_seconds = float(claim_lease_seconds)
        self._session_factory = session_factory
        self._boundaries = JobStore(
            application=application,
            engine=engine,
            session_factory=session_factory,
            sqlite_busy_timeout_seconds=sqlite_busy_timeout_seconds,
            node_id=None,
        )

    # ---- plumbing -----------------------------------------------------

    def _write(self, operation: Callable[[Any], _T]) -> _T:
        """Run ``operation(session)`` in one immediate transaction, retrying contention."""

        deadline = time.monotonic() + _RETRY_BUDGET_SECONDS
        failures = 0
        while True:
            try:
                with self._boundaries.acquire_boundary() as session:
                    return operation(session)
            except JobStoreContended:
                failures += 1
                if time.monotonic() >= deadline:
                    raise
                time.sleep(
                    contention_backoff_seconds(
                        failure_count=failures, initial_seconds=0.005, maximum_seconds=0.1
                    )
                )

    @staticmethod
    def _now(now: float | None) -> float:
        return float(time.time() if now is None else now)

    def _row(self, session: Any, dispatch_id: str) -> Mapping[str, Any] | None:
        row: Mapping[str, Any] | None = (
            session.execute(
                select(TABLE).where(
                    TABLE.c.id == dispatch_id, TABLE.c.application == self.application
                )
            )
            .mappings()
            .first()
        )
        return row

    def _status(self, row: Mapping[str, Any]) -> JobStatus:
        state: JobState = (
            "pending" if row["state"] in {"queued", "claimed"} else cast(JobState, row["state"])
        )
        return JobStatus(
            id=str(row["id"]),
            operation=str(row["operation"]),
            idempotency_key=str(row["idempotency_key"]),
            state=state,
            attempt=int(row["generation"]),
            max_attempts=int(row["max_attempts"]),
            checkpoint_sequence=0,
            checkpoint_id=None,
            checkpointed_at=None,
            lease_expires_at=row["claim_expires_at"],
            cancel_requested_at=row["cancel_requested_at"],
            cancel_reason=row["cancel_reason"],
            request_id=row["request_id"],
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
            started_at=row["started_at"],
            completed_at=row["completed_at"],
            last_error_type=row["last_error_type"],
            last_error_message=row["last_error_message"],
            node_id=row["claimed_by_node"],
            result=None if row["result"] is None else json.loads(row["result"]),
            origin_node=self.node_id,
        )

    # ---- origin API ---------------------------------------------------

    def has_waiting(self, session: Any, *, operation: str, key_prefix: str) -> bool:
        """Whether a routed job of ``operation`` whose key starts with ``key_prefix`` waits to start."""

        return (
            session.execute(
                select(TABLE.c.id)
                .where(
                    TABLE.c.application == self.application,
                    TABLE.c.state.in_(("queued", "claimed")),
                    TABLE.c.operation == operation,
                    TABLE.c.idempotency_key.startswith(key_prefix, autoescape=True),
                )
                .limit(1)
            ).first()
            is not None
        )

    def enqueue(
        self,
        session: Any,
        *,
        operation: str,
        payload: Mapping[str, Any],
        idempotency_key: str,
        queue: str,
        max_attempts: int,
        request_id: str | None,
        requirements: Mapping[str, Any],
        placement_timeout_seconds: float | None,
        priority_seconds: float = 0.0,
        now: float | None = None,
    ) -> JobHandle:
        key = str(idempotency_key).strip()
        if not key:
            raise ValueError("idempotency_key must be a non-empty string")
        if len(key) > 255:
            raise ValueError("idempotency_key must be at most 255 characters")
        encoded, fingerprint = canonical_json(payload, label="job payload")
        timestamp = self._now(now)
        dispatch_id = str(uuid.uuid4())
        result = session.execute(
            sqlite_insert(TABLE)
            .values(
                id=dispatch_id,
                application=self.application,
                operation=operation,
                payload=encoded,
                payload_fingerprint=fingerprint,
                idempotency_key=key,
                queue=queue,
                tenant=current_tenant(),
                requirements=canonical_bytes(dict(requirements)).decode(),
                place_by=(
                    None
                    if placement_timeout_seconds is None
                    else timestamp + placement_timeout_seconds
                ),
                state="queued",
                generation=0,
                max_attempts=int(max_attempts),
                request_id=request_id,
                created_at=timestamp,
                updated_at=timestamp,
                revision=0,
                offer_at=timestamp - priority_seconds,
            )
            .on_conflict_do_nothing(index_elements=["application", "idempotency_key"])
        )
        if result.rowcount == 1:
            _note_queued_change(session, new_work=True)
            note_job_change(session, dispatch_id, "pending", operation)
            return JobHandle(dispatch_id, operation, key, "pending", None, self.node_id)
        existing = (
            session.execute(
                select(TABLE).where(
                    TABLE.c.application == self.application, TABLE.c.idempotency_key == key
                )
            )
            .mappings()
            .first()
        )
        if existing is None:
            raise RuntimeError("job idempotency conflict did not resolve to a row")
        if existing["operation"] != operation or existing["payload_fingerprint"] != fingerprint:
            raise JobIdempotencyConflict(
                "idempotency_key is already reserved for different job work"
            )
        return JobHandle(
            str(existing["id"]),
            str(existing["operation"]),
            str(existing["idempotency_key"]),
            self._status(existing).state,
            None,
            self.node_id,
        )

    def move(
        self,
        dispatch_id: str,
        *,
        queue: str,
        payload: Mapping[str, Any] | None = None,
        requirements: Mapping[str, Any] | None = None,
        placement_timeout_seconds: float | None = None,
        priority_seconds: float | None = None,
        session: Any | None = None,
        now: float | None = None,
    ) -> JobMove | None:
        """Change where a queued job runs; a job that a runner claimed stays as it is.

        One update changes the row only while it is queued, so of a move and a claim exactly one
        wins. The new revision ends every offer of the row that a runner still holds. The payload
        fingerprint stays the one of the enqueue: the same enqueue finds the job again.
        """

        timestamp = self._now(now)
        values: dict[str, Any] = {
            "queue": queue,
            "revision": TABLE.c.revision + 1,
            "updated_at": timestamp,
        }
        if payload is not None:
            values["payload"] = canonical_json(payload, label="job payload")[0]
        if requirements is not None:
            values["requirements"] = canonical_bytes(dict(requirements)).decode()
        if placement_timeout_seconds is not None:
            values["place_by"] = timestamp + placement_timeout_seconds
        if priority_seconds is not None:
            values["offer_at"] = TABLE.c.created_at - priority_seconds

        def operation(active: Any) -> JobMove | None:
            moved = active.execute(
                update(TABLE)
                .where(
                    TABLE.c.id == dispatch_id,
                    TABLE.c.application == self.application,
                    TABLE.c.state == "queued",
                )
                .values(**values)
            )
            row = self._row(active, dispatch_id)
            if row is None:
                return None
            if moved.rowcount == 1:
                _note_queued_change(active, new_work=True)
            return JobMove(moved.rowcount == 1, self._status(row))

        if session is not None:
            return operation(session)
        return self._write(operation)

    def queued_offer(self, dispatch_id: str) -> JobOffer | None:
        """The offer of the queued job ``dispatch_id`` of this node; ``None`` when none waits."""

        with self._session_factory() as reader:
            row = (
                reader.execute(
                    select(TABLE).where(
                        TABLE.c.id == dispatch_id,
                        TABLE.c.application == self.application,
                        TABLE.c.state == "queued",
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            return None
        return JobOffer(
            origin_node=self.node_id,
            dispatch_id=str(row["id"]),
            operation=str(row["operation"]),
            queue=str(row["queue"]),
            requirements=json.loads(row["requirements"]),
            created_at=float(row["created_at"]),
            priority_seconds=round(float(row["created_at"]) - float(row["offer_at"]), 6),
            revision=int(row["revision"]),
        )

    def queued_counts(self) -> dict[str, int]:
        """``{queue: count}`` of this node's queued dispatch rows; at most 64 queues."""

        with self._session_factory() as reader:
            rows = reader.execute(
                select(TABLE.c.queue, func.count())
                .where(TABLE.c.application == self.application, TABLE.c.state == "queued")
                .group_by(TABLE.c.queue)
                .order_by(func.count().desc(), TABLE.c.queue)
                .limit(MAX_QUEUED_QUEUES)
            ).all()
        return {str(queue): min(int(count), MAX_QUEUED_COUNT) for queue, count in rows}

    def offers(
        self,
        *,
        queues: Sequence[str],
        labels: frozenset[str],
        operations: frozenset[str],
        skip: Collection[tuple[str, int]] = (),
        tenant: str | None = None,
    ) -> list[dict[str, Any]]:
        """List the first queued jobs of ``queues`` that a runner with ``labels`` may take.

        Only jobs whose operation is in ``operations`` are offered. ``skip`` names the jobs that
        the runner does not want, as pairs of dispatch ID and revision: a job that moved since is
        offered again. The query itself leaves out unsuitable jobs, so they never hide another job.

        An offer carries no payload. ``tenant`` is the tenant of the caller's certificate: a runner
        bound to a tenant sees only the jobs of that tenant, and a runner without a tenant sees
        every job. At most ``OFFER_LIMIT`` offers are returned.
        """

        conditions = [
            TABLE.c.application == self.application,
            TABLE.c.state == "queued",
            TABLE.c.queue.in_(list(queues)),
            TABLE.c.operation.in_(sorted(operations)),
            _labels_met(labels),
        ]
        if tenant is not None:
            conditions.append(TABLE.c.tenant == tenant)
        if skip:
            # One text key: SQLite looks it up in an index, but it scans a list of pairs per row.
            offered = TABLE.c.id + ":" + TABLE.c.revision.cast(String)
            conditions.append(offered.not_in([f"{item}:{revision}" for item, revision in skip]))
        with self._session_factory() as reader:
            rows = (
                reader.execute(
                    select(TABLE)
                    .where(*conditions)
                    .order_by(TABLE.c.offer_at, TABLE.c.id)
                    .limit(OFFER_LIMIT)
                )
                .mappings()
                .all()
            )
        return [
            {
                "dispatch_id": row["id"],
                "revision": int(row["revision"]),
                "operation": row["operation"],
                "queue": row["queue"],
                "requirements": json.loads(row["requirements"]),
                "created_at": float(row["created_at"]),
                # A time has a resolution below one microsecond: the rounding gives back the value
                # of the enqueue or the move.
                "priority_seconds": round(float(row["created_at"]) - float(row["offer_at"]), 6),
            }
            for row in rows
        ]

    def claim(
        self,
        *,
        caller: str,
        dispatch_id: str,
        revision: int,
        queues: Sequence[str],
        labels: frozenset[str],
        operations: frozenset[str],
        tenant: str | None = None,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        """Claim the queued job ``dispatch_id`` for ``caller``, when it still matches.

        The job must be queued, at the offered ``revision``, in one of ``queues``, of ``tenant`` (when given), of an operation
        in ``operations``, and every label it requires must be in ``labels``. Otherwise the answer
        is ``None``. The placement deadline ends with the first claim.
        """

        timestamp = self._now(now)

        def operation(session: Any) -> dict[str, Any] | None:
            conditions = [
                TABLE.c.id == dispatch_id,
                TABLE.c.application == self.application,
                TABLE.c.state == "queued",
                TABLE.c.revision == revision,
                TABLE.c.queue.in_(list(queues)),
                TABLE.c.operation.in_(sorted(operations)),
                _labels_met(labels),
            ]
            if tenant is not None:
                conditions.append(TABLE.c.tenant == tenant)
            row = session.execute(select(TABLE).where(*conditions)).mappings().first()
            if row is None:
                return None
            generation = int(row["generation"]) + 1
            claimed = session.execute(
                update(TABLE)
                .where(TABLE.c.id == row["id"], TABLE.c.state == "queued")
                .values(
                    state="claimed",
                    generation=generation,
                    claimed_by_node=caller,
                    claim_expires_at=timestamp + self.claim_lease_seconds,
                    place_by=None,
                    updated_at=timestamp,
                )
            )
            if claimed.rowcount != 1:
                return None
            _note_queued_change(session, new_work=False)
            return {
                "dispatch_id": row["id"],
                "generation": generation,
                "operation": row["operation"],
                "payload": row["payload"],
                "idempotency_key": row["idempotency_key"],
                "max_attempts": int(row["max_attempts"]),
                "request_id": row["request_id"],
            }

        return self._write(operation)

    def renew(
        self, *, caller: str, items: Sequence[tuple[str, int]], now: float | None = None
    ) -> dict[str, list[str]]:
        timestamp = self._now(now)

        def operation(session: Any) -> dict[str, list[str]]:
            stale: list[str] = []
            cancel: list[str] = []
            for dispatch_id, generation in items:
                row = self._row(session, dispatch_id)
                if (
                    row is None
                    or int(row["generation"]) != int(generation)
                    or row["claimed_by_node"] != caller
                    or row["state"] not in LIVE
                ):
                    stale.append(dispatch_id)
                    continue
                session.execute(
                    update(TABLE)
                    .where(TABLE.c.id == dispatch_id)
                    .values(
                        claim_expires_at=timestamp + self.claim_lease_seconds,
                        updated_at=timestamp,
                    )
                )
                if row["cancel_requested_at"] is not None:
                    cancel.append(dispatch_id)
            return {"stale": stale, "cancel": cancel}

        return self._write(operation)

    def report(
        self,
        *,
        caller: str,
        dispatch_id: str,
        generation: int,
        state: str,
        error_type: str | None = None,
        error_message: str | None = None,
        result: str | None = None,
        now: float | None = None,
    ) -> bool:
        if state not in {"claimed", "running"} | TERMINAL:
            raise ValueError(f"invalid dispatch report state: {state!r}")
        timestamp = self._now(now)

        def operation(session: Any) -> bool:
            row = self._row(session, dispatch_id)
            if (
                row is None
                or int(row["generation"]) != int(generation)
                or row["claimed_by_node"] != caller
                or row["state"] not in LIVE
            ):
                return False
            if state == "claimed" or state == row["state"]:
                return True
            values: dict[str, Any] = {"state": state, "updated_at": timestamp}
            if state == "running":
                values["started_at"] = timestamp
            else:
                values.update(
                    completed_at=timestamp,
                    claim_expires_at=None,
                    last_error_type=(error_type or None) and str(error_type)[:255],
                    last_error_message=(error_message or None) and str(error_message)[:2048],
                    result=result,
                )
            session.execute(update(TABLE).where(TABLE.c.id == dispatch_id).values(**values))
            note_job_change(session, dispatch_id, state, row["operation"])
            return True

        return self._write(operation)

    def expire(self, *, now: float | None = None) -> int:
        timestamp = self._now(now)

        def operation(session: Any) -> int:
            rows = (
                session.execute(
                    select(TABLE).where(
                        TABLE.c.application == self.application,
                        TABLE.c.state.in_(list(LIVE)),
                        TABLE.c.claim_expires_at < timestamp,
                    )
                )
                .mappings()
                .all()
            )
            for row in rows:
                if int(row["generation"]) < int(row["max_attempts"]):
                    values: dict[str, Any] = {
                        "state": "queued",
                        "claimed_by_node": None,
                        "claim_expires_at": None,
                        "updated_at": timestamp,
                    }
                else:
                    values = {
                        "state": "failed",
                        "claim_expires_at": None,
                        "completed_at": timestamp,
                        "updated_at": timestamp,
                        "last_error_type": "NodeLost",
                        "last_error_message": "The runner node stopped renewing its claim.",
                    }
                expired = session.execute(
                    update(TABLE)
                    .where(TABLE.c.id == row["id"], TABLE.c.generation == row["generation"])
                    .values(**values)
                )
                if expired.rowcount == 1 and values["state"] == "queued":
                    _note_queued_change(session, new_work=True)
                if expired.rowcount == 1 and (
                    values["state"] == "failed" or row["state"] == "running"
                ):
                    note_job_change(
                        session,
                        row["id"],
                        "failed" if values["state"] == "failed" else "pending",
                        row["operation"],
                    )
            unplaceable = session.execute(
                update(TABLE)
                .where(
                    TABLE.c.application == self.application,
                    TABLE.c.state == "queued",
                    TABLE.c.place_by.is_not(None),
                    TABLE.c.place_by < timestamp,
                )
                .values(
                    state="failed",
                    completed_at=timestamp,
                    updated_at=timestamp,
                    last_error_type="Unplaceable",
                    last_error_message="No runner admitted the job before its placement deadline.",
                )
                .returning(TABLE.c.id, TABLE.c.operation)
            ).all()
            for dispatch_id, operation in unplaceable:
                note_job_change(session, dispatch_id, "failed", operation)
            if unplaceable:
                _note_queued_change(session, new_work=False)
            return len(rows) + len(unplaceable)

        return self._write(operation)

    def cancel(
        self,
        dispatch_id: str,
        *,
        reason: str | None = None,
        session: Any | None = None,
        now: float | None = None,
    ) -> JobStatus | None:
        timestamp = self._now(now)

        def operation(active: Any) -> JobStatus | None:
            row = self._row(active, dispatch_id)
            if row is None:
                return None
            text = None if reason is None else str(reason)[:2048]
            if row["state"] == "queued":
                values: dict[str, Any] = {
                    "state": "cancelled",
                    "cancel_requested_at": timestamp,
                    "cancel_reason": text,
                    "completed_at": timestamp,
                    "updated_at": timestamp,
                }
            elif row["state"] in LIVE and row["cancel_requested_at"] is None:
                values = {
                    "cancel_requested_at": timestamp,
                    "cancel_reason": text,
                    "updated_at": timestamp,
                }
            else:
                return self._status(row)
            active.execute(update(TABLE).where(TABLE.c.id == dispatch_id).values(**values))
            if values.get("state") == "cancelled":
                note_job_change(active, dispatch_id, "cancelled", row["operation"])
                _note_queued_change(active, new_work=False)
            return self._status(self._row(active, dispatch_id))  # type: ignore[arg-type]

        if session is not None:
            return operation(session)
        return self._write(operation)

    def tenant_of(self, dispatch_id: str) -> str | None:
        """The tenant of the request that enqueued a dispatch row, or ``None``."""

        with self._session_factory() as reader:
            return cast(
                "str | None",
                reader.execute(
                    select(TABLE.c.tenant).where(
                        TABLE.c.id == dispatch_id, TABLE.c.application == self.application
                    )
                ).scalar_one_or_none(),
            )

    def finished_jobs(self, *, queue: str, cutoff: float, limit: int) -> Any:
        """Select the IDs of at most ``limit`` finished dispatch rows of ``queue`` older than ``cutoff``.

        A row was created before it ended, and its ``offer_at`` is at most the largest priority
        later, so ``ix_stackemic_job_dispatch_claimable`` searches the ``offer_at`` range of one
        queue and ``completed_at`` only filters it.
        """

        return (
            select(TABLE.c.id)
            .where(
                TABLE.c.application == self.application,
                TABLE.c.queue == queue,
                TABLE.c.state.in_(sorted(TERMINAL)),
                TABLE.c.offer_at < cutoff + MAX_PRIORITY_SECONDS,
                TABLE.c.completed_at < cutoff,
            )
            .limit(limit)
        )

    def next_queue(self, after: str | None) -> Any:
        """Select the first queue name after ``after`` that has dispatch rows of this application."""

        statement = select(func.min(TABLE.c.queue)).where(TABLE.c.application == self.application)
        return statement if after is None else statement.where(TABLE.c.queue > after)

    def delete_finished(self, *, cutoff: float, limit: int) -> int:
        """Delete one batch of finished dispatch rows, queue by queue; return how many.

        One batch is one write transaction that deletes at most ``limit`` rows, so it holds the
        SQLite writer lock for a short time. A contended lock raises ``JobStoreContended`` to the caller, which waits.
        """

        with self._boundaries.acquire_boundary() as session:
            ids: list[str] = []
            queue: str | None = None
            while len(ids) < limit:
                queue = session.execute(self.next_queue(queue)).scalar()
                if queue is None:
                    break
                ids.extend(
                    session.execute(
                        self.finished_jobs(queue=queue, cutoff=cutoff, limit=limit - len(ids))
                    ).scalars()
                )
            if ids:
                session.execute(delete(TABLE).where(TABLE.c.id.in_(ids)))
            return len(ids)

    def get(self, dispatch_id: str, *, session: Any | None = None) -> JobStatus | None:
        if session is not None:
            row = self._row(session, dispatch_id)
            return None if row is None else self._status(row)
        with self._session_factory() as reader:
            row = self._row(reader, dispatch_id)
            return None if row is None else self._status(row)


def job_status_to_wire(status: JobStatus) -> dict[str, Any]:
    return dataclasses.asdict(status)


def job_status_from_wire(value: object) -> JobStatus:
    names = {field.name for field in dataclasses.fields(JobStatus)}
    if not isinstance(value, dict) or set(value) != names:
        raise ProtocolError("job status is malformed")
    try:
        return JobStatus(**value)
    except TypeError as error:
        raise ProtocolError("job status is malformed") from error


def _offer(origin: str, raw: Mapping[str, Any]) -> JobOffer:
    return JobOffer(
        origin_node=origin,
        dispatch_id=str(raw["dispatch_id"]),
        operation=str(raw["operation"]),
        queue=str(raw["queue"]),
        requirements=dict(raw.get("requirements") or {}),
        created_at=float(raw["created_at"]),
        priority_seconds=float(raw["priority_seconds"]),
        revision=int(raw["revision"]),
    )


_REPORT_STATE = {
    "pending": "claimed",
    "retry": "claimed",
    "running": "running",
    "succeeded": "succeeded",
    "failed": "failed",
    "cancelled": "cancelled",
}


class DispatchClient:
    """Runner side: pull routed jobs when capacity is free, then report and renew them."""

    def __init__(self, runtime: "NetworkRuntime") -> None:
        self.runtime = runtime
        self._cursor = 0
        # Per origin: the record version at its last answer without a job for this runner.
        self._asked: dict[str, int] = {}
        # Per origin: when to ask again after a failure or a refusal, and the failures so far.
        self._retry: dict[str, tuple[float, int]] = {}
        # Refused jobs by (origin, dispatch ID, revision): when to offer them again, and how often
        # they failed. A job that moved has a new revision, so its refusal ends.
        self._refused: dict[tuple[str, str, int], tuple[float, int]] = {}
        # Jobs left for a better node, by the key of ``_refused``: the end of the first wait, and
        # until when the job stays hidden.
        self._waiting: dict[tuple[str, str, int], tuple[float, float]] = {}
        # Counts the calls of ``admission_changed``, so that a request that began before one shows.
        self._admission_changes = 0
        # Admitted offers whose release is still due, by (origin, dispatch ID).
        self._admitted: dict[tuple[str, str], tuple[JobOffer, JobAdmission | None]] = {}

    @property
    def _jobs(self) -> Any:
        return self.runtime.app.jobs

    def _trusted_origin(self, session: Any) -> bool:
        """An origin whose certificate has a job role and no tenant may route jobs here."""

        certificate = session.certificate
        allowed = set(self.runtime.config.job_permissions)
        return (
            certificate is not None
            and certificate.tenant is None
            and bool(allowed & set(certificate.permissions))
        )

    def _origins(self) -> list[str | None]:
        """``None`` stands for the local dispatch store; origins that announce new queued jobs follow.

        An origin that answered without a job is asked again when its member record changes, or
        when its retry time has passed.
        """

        runtime = self.runtime
        wanted = {*runtime.config.queues, f"node:{runtime.node_id}"}
        now = runtime.now()
        origins = sorted(
            view.node_id
            for view in runtime.peers.nodes()
            if view.state in {"connected", "alive"}
            and view.application == runtime.application
            and wanted & set(runtime.peers.queued_of(view.node_id))
            and self._worth_asking(view.node_id, now)
        )
        return [None, *origins]

    def _worth_asking(self, origin: str, now: float) -> bool:
        retry = self._retry.get(origin)
        if retry is not None and retry[1] > 0 and retry[0] > now:
            return False  # a failure: wait for the retry time, whatever the record says
        due = retry is not None and retry[0] <= now
        return due or self.runtime.peers.record_version(origin) > self._asked.get(origin, -1)

    def origin_announced_work(self, node_id: str) -> None:
        """Wake the job runner when the record of ``node_id`` names a queue that this runner takes."""

        runtime = self.runtime
        jobs = getattr(runtime.app, "jobs", None)
        if jobs is None:
            return
        wanted = {*runtime.config.queues, f"node:{runtime.node_id}"}
        if wanted & set(runtime.peers.queued_of(node_id)):
            jobs._wake()

    def admission_changed(self) -> None:
        """Ask for the refused jobs again now. Call it on the network loop.

        The failure count of each refusal stays: a job that this runner always refuses still waits
        longer each time. The retry time of an origin that failed stays too.
        """

        now = self.runtime.now()
        self._admission_changes += 1
        for key, (_retry_at, failures) in self._refused.items():
            self._refused[key] = (now, failures)
        for origin, (_retry_at, failures) in self._retry.items():
            if failures == 0:
                self._retry[origin] = (now, 0)
        self._jobs._wake()

    def nodes_changed(self) -> None:
        """Look at the waiting jobs again now: a node published other resources.

        Call it on the network loop. The end of the first wait of a job does not move.
        """

        if not self._waiting:
            return
        now = self.runtime.now()
        self._admission_changes += 1
        for key, (deadline, _hidden_until) in self._waiting.items():
            self._waiting[key] = (deadline, now)
            origin = key[0]
            if self._retry.get(origin, (0.0, 0))[1] == 0:
                self._retry[origin] = (now, 0)
        self._jobs._wake()

    def _failed(self, origin: str) -> None:
        failures = self._retry.get(origin, (0.0, 0))[1]
        delay = min(REMOTE_RETRY_SECONDS * 2 ** min(failures, 32), REMOTE_RETRY_MAX_SECONDS)
        self._retry[origin] = (self.runtime.now() + delay, failures + 1)

    async def pull_one(self) -> bool:
        """Claim one routed job that the runner admits; write it locally."""

        runtime = self.runtime
        queues = [*runtime.config.queues, f"node:{runtime.node_id}"]
        labels = list(runtime.config.labels)
        operations = sorted(self._jobs.routable_operation_ids())
        origins = self._origins()
        start = self._cursor % len(origins)
        self._cursor += 1
        for offset in range(len(origins)):
            origin = origins[(start + offset) % len(origins)]
            name = origin or runtime.node_id
            version = runtime.peers.record_version(origin) if origin is not None else 0
            changes = self._admission_changes
            asked_at = runtime.now()
            try:
                offers = await self._offers_from(
                    origin, queues, labels, operations, self._skip(name)
                )
            except (NetworkError, JobStoreContended) as error:
                logger.debug("job offers from %s failed: %s", name, error)
                if origin is not None:
                    self._failed(origin)
                continue
            if origin is not None:
                now = runtime.now()
                # The jobs that the request hid. A wait that ended since makes the origin due.
                refused_until = [
                    at for key, (at, _) in self._refused.items() if key[0] == name and at > asked_at
                ]
                refused_until += [
                    hidden
                    for key, (_, hidden) in self._waiting.items()
                    if key[0] == name and hidden > asked_at
                ]
                if len(self._refused) >= MAX_REFUSALS:
                    # A full memory cannot hide every refused job, so the origin always has an
                    # offer: only its retry time or a new record makes this runner ask again.
                    self._asked[origin] = version
                if changes != self._admission_changes:
                    # The answer leaves out jobs that this runner refused before the change.
                    self._retry[origin] = (now, 0)
                elif offers:
                    # Offered jobs that this runner may take later: ask again after the retry time.
                    self._retry[origin] = (now + REMOTE_RETRY_SECONDS, 0)
                else:
                    self._asked[origin] = version
                    if refused_until:
                        # The origin hides the refused jobs until their backoff ends.
                        self._retry[origin] = (min(refused_until), 0)
                    else:
                        self._retry.pop(origin, None)
            for raw in offers:
                offer = _offer(name, raw)
                # Another worker of this runner admitted the offer and is claiming it; a second
                # admission would share its release key and release the claim as not_claimed.
                if (name, offer.dispatch_id) in self._admitted:
                    continue
                # Read the nodes here, not before the request: one that became full during the
                # request must not make this job wait, because nothing would wake it again.
                nodes = runtime.peers.nodes() if runtime.ledger is not None else ()
                if not self._admit(offer, nodes):
                    continue
                try:
                    job = await self._claim(origin, offer, queues, labels, operations)
                except (NetworkError, JobStoreContended) as error:
                    logger.debug("job claim from %s failed: %s", name, error)
                    if origin is not None:
                        self._failed(origin)
                    job = None
                if job is None:
                    self._release(name, offer.dispatch_id, "not_claimed")
                    continue
                try:
                    await self._store_locally(name, {**job, "requirements": offer.requirements})
                except Exception:
                    logger.exception("storing a pulled job failed; the claim will expire")
                    self._release(name, offer.dispatch_id, "lost")
                    continue
                self._waiting.pop((name, offer.dispatch_id, offer.revision), None)
                if origin is not None:
                    self._asked.pop(origin, None)
                    self._retry.pop(origin, None)
                return True
            if origin is not None:
                self._ask_after_wait(name)
        return False

    def _ask_after_wait(self, origin: str) -> None:
        """Ask ``origin`` again when the first of its waiting jobs stops being hidden."""

        now = self.runtime.now()
        retry = self._retry.get(origin)
        hidden = [
            until for key, (_, until) in self._waiting.items() if key[0] == origin and until > now
        ]
        if not hidden or (retry is not None and retry[1] > 0):
            return
        until = min(hidden)
        if retry is None or until < retry[0]:
            self._retry[origin] = (until, 0)

    async def _offers_from(
        self,
        origin: str | None,
        queues: list[str],
        labels: list[str],
        operations: list[str],
        skip: list[tuple[str, int]],
    ) -> list[Mapping[str, Any]]:
        runtime = self.runtime
        if origin is None:
            local: list[Mapping[str, Any]] = await anyio.to_thread.run_sync(
                lambda: runtime.dispatch.offers(
                    queues=queues,
                    labels=frozenset(labels),
                    operations=frozenset(operations),
                    skip=skip,
                )
            )
            return local
        session = await runtime.peers.connect(origin)
        if not self._trusted_origin(session):
            logger.debug("ignoring jobs offered by %s: no trusted job role", origin)
            return []
        answer = await request(
            session.connection,
            "jobs.offer",
            {"queues": queues, "labels": labels, "operations": operations, "skip": skip},
            max_bytes=runtime.config.max_message_bytes,
            timeout=runtime.config.rpc_timeout_seconds,
        )
        return answer.get("offers") or []

    async def _claim(
        self,
        origin: str | None,
        offer: JobOffer,
        queues: list[str],
        labels: list[str],
        operations: list[str],
    ) -> dict[str, Any] | None:
        runtime = self.runtime
        if origin is None:
            claimed = await anyio.to_thread.run_sync(
                lambda: runtime.dispatch.claim(
                    caller=runtime.node_id,
                    dispatch_id=offer.dispatch_id,
                    revision=offer.revision,
                    queues=queues,
                    labels=frozenset(labels),
                    operations=frozenset(operations),
                    now=runtime.now(),
                )
            )
            if claimed is None:
                return None
            return {**claimed, "payload": json.loads(claimed["payload"])}
        session = await runtime.peers.connect(origin)
        if not self._trusted_origin(session):
            logger.debug("ignoring a job claim from %s: no trusted job role", origin)
            return None
        answer = await request(
            session.connection,
            "jobs.claim",
            {
                "dispatch_id": offer.dispatch_id,
                "revision": offer.revision,
                "queues": queues,
                "labels": labels,
                "operations": operations,
            },
            max_bytes=runtime.config.max_message_bytes,
            timeout=runtime.config.rpc_timeout_seconds,
        )
        return answer.get("job")

    # ---- admission -----------------------------------------------------

    def _admit(self, offer: JobOffer, nodes: tuple[NodeView, ...] = ()) -> bool:
        """Decide about ``offer`` with the policy of its application.

        On a node that publishes capacity, the routing strategy comes first: it can refuse the
        job, or leave it once for a better node. Then the admission object is asked, and the
        demand of the job is reserved. A refusal starts or extends a backoff.
        """

        policy = self._jobs.policy_of(offer.operation)
        key = (offer.origin_node, offer.dispatch_id, offer.revision)
        ledger = self.runtime.ledger
        demand = JobDemand()
        if ledger is not None:
            try:
                demand = JobDemand.of(offer.requirements)
            except ValueError:
                self._refuse(key)
                return False
            decision = self._route(policy.routing or most_room, offer, key, nodes)
            if decision is Decision.WAIT:
                return False
            if decision is Decision.REFUSE:
                self._refuse(key)
                return False
        admission = policy.admission
        admitted = True
        if admission is not None:
            try:
                admitted = bool(admission.admit(offer))
            except Exception:
                logger.exception("job admission failed")
                admitted = False
        if (
            admitted
            and ledger is not None
            and not ledger.try_reserve(("dispatch", *key[:2]), demand)
        ):
            self._release_admission(admission, offer, "not_claimed")
            admitted = False
        if not admitted:
            self._refuse(key)
            return False
        if admission is not None or ledger is not None:
            self._admitted[key[:2]] = (offer, admission)
        return True

    def _route(
        self,
        strategy: RoutingStrategy,
        offer: JobOffer,
        key: tuple[str, str, int],
        nodes: tuple[NodeView, ...],
    ) -> Decision:
        now = self.runtime.now()
        waiting = self._waiting.get(key)
        own = next(node for node in nodes if node.state == "self")
        decision = decide(
            strategy,
            offer,
            own,
            nodes,
            application=self.runtime.application,
            waited=waiting is not None and now >= waiting[0],
        )
        if decision is Decision.WAIT:
            deadline = waiting[0] if waiting is not None else now + WAIT_SECONDS
            self._waiting[key] = (deadline, deadline)
            if len(self._waiting) > MAX_REFUSALS:
                del self._waiting[min(self._waiting, key=lambda item: self._waiting[item][0])]
        return decision

    def _refuse(self, key: tuple[str, str, int]) -> None:
        failures = self._refused.get(key, (0.0, 0))[1] + 1
        # The bound of the exponent keeps the power inside a float; the maximum applies before it.
        delay = min(
            REFUSAL_BACKOFF_BASE_SECONDS * 2 ** min(failures, 32), REFUSAL_BACKOFF_MAX_SECONDS
        )
        self._refused[key] = (self.runtime.now() + delay, failures)
        if len(self._refused) > MAX_REFUSALS:
            oldest = sorted(self._refused, key=lambda item: self._refused[item][0])
            for stale in oldest[: len(self._refused) - MAX_REFUSALS]:
                del self._refused[stale]

    def _skip(self, origin: str) -> list[tuple[str, int]]:
        """The jobs of ``origin`` that this runner refused or left to wait, and does not want
        offered yet."""

        now = self.runtime.now()
        skip: list[tuple[str, int]] = []
        for key, (retry_at, _failures) in tuple(self._refused.items()):
            if retry_at < now - REFUSAL_BACKOFF_MAX_SECONDS:
                del self._refused[key]
            elif key[0] == origin and retry_at > now and len(skip) < MAX_OFFER_SKIP:
                skip.append(key[1:])
        for key, (deadline, hidden_until) in tuple(self._waiting.items()):
            if deadline < now - WAIT_KEPT_SECONDS:
                del self._waiting[key]
            elif key[0] == origin and hidden_until > now and len(skip) < MAX_OFFER_SKIP:
                skip.append(key[1:])
        return skip

    def _release_admission(
        self, admission: JobAdmission | None, offer: JobOffer, outcome: ReleaseOutcome
    ) -> None:
        if admission is None:
            return
        try:
            admission.release(offer, outcome)
        except Exception:
            logger.exception("job admission release failed")

    def _release(self, origin: str, dispatch_id: str, outcome: ReleaseOutcome) -> None:
        """Tell the admission object how an admitted offer ended; at most once per admission.

        It also frees the reservation of a job that never started. A job that ended leaves room
        on this runner, so the refused jobs are offered again.
        """

        admitted = self._admitted.pop((origin, dispatch_id), None)
        if admitted is None:
            return
        offer, admission = admitted
        if self.runtime.ledger is not None:
            self.runtime.ledger.withdraw(("dispatch", origin, dispatch_id))
        self._release_admission(admission, offer, outcome)
        if outcome != "not_claimed":
            self.admission_changed()

    def release_all(self) -> None:
        """Release every outstanding admitted offer as lost (the node stops)."""

        for origin, dispatch_id in tuple(self._admitted):
            self._release(origin, dispatch_id, "lost")

    async def _store_locally(self, origin: str, job: Mapping[str, Any]) -> None:
        store = self._jobs._store
        dispatch_id = str(job["dispatch_id"])
        generation = int(job["generation"])

        def write() -> None:
            session = self.runtime.app.database_runtime.session_local()
            try:
                store.enqueue(
                    session,
                    operation=str(job["operation"]),
                    payload=job["payload"],
                    idempotency_key=f"dispatch:{origin}:{dispatch_id}:{generation}",
                    max_attempts=max(
                        1, min(int(job["max_attempts"]), self._jobs.config.max_attempts)
                    ),
                    request_id=job.get("request_id"),
                    origin_node=origin,
                    dispatch_id=dispatch_id,
                    dispatch_generation=generation,
                    requirements=job.get("requirements"),
                )
                session.commit()
            finally:
                session.close()

        await anyio.to_thread.run_sync(write)

    # ---- report and renew ----------------------------------------------

    async def report_loop(self) -> None:
        interval = self.runtime.config.heartbeat_interval_seconds
        while True:
            await asyncio.sleep(interval)
            try:
                await self.report_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("job report tick failed")

    async def report_once(self) -> None:
        store = self._jobs._store
        rows = await anyio.to_thread.run_sync(store.routed_pending_report)
        live_by_origin: dict[str, list[Mapping[str, Any]]] = {}
        for row in rows:
            mapped = _REPORT_STATE[row["state"]]
            origin = row["origin_node"]
            if row["reported_state"] != mapped and (
                mapped != "claimed" or row["reported_state"] is None
            ):
                accepted = await self._report(origin, row, mapped)
                if accepted is None:
                    continue
                if accepted and mapped in TERMINAL:
                    self._release(origin, row["dispatch_id"], cast(ReleaseOutcome, mapped))
                if not accepted:
                    self._release(origin, row["dispatch_id"], "lost")
                    await self._cancel_local(row["id"], "The origin no longer owns this dispatch.")
                    mapped = row["state"] if row["state"] in TERMINAL else "cancelled"
                try:
                    await anyio.to_thread.run_sync(store.set_reported_state, row["id"], mapped)
                except JobStoreContended:
                    pass
            if mapped not in TERMINAL:
                live_by_origin.setdefault(origin, []).append(row)
        for origin, jobs in live_by_origin.items():
            await self._renew(origin, jobs)

    async def _report(self, origin: str, row: Mapping[str, Any], state: str) -> bool | None:
        runtime = self.runtime
        body = {
            "dispatch_id": row["dispatch_id"],
            "generation": row["dispatch_generation"],
            "state": state,
            "error_type": row["last_error_type"] if state == "failed" else None,
            "error_message": row["last_error_message"] if state == "failed" else None,
            "result": row["result"] if state in TERMINAL else None,
        }
        try:
            if origin == runtime.node_id:
                reported: bool | None = await anyio.to_thread.run_sync(
                    lambda: runtime.dispatch.report(
                        caller=runtime.node_id,
                        dispatch_id=str(body["dispatch_id"]),
                        generation=int(body["generation"]),
                        state=state,
                        error_type=body["error_type"],
                        error_message=body["error_message"],
                        result=body["result"],
                        now=runtime.now(),
                    )
                )
                return reported
            session = await runtime.peers.connect(origin)
            answer = await request(
                session.connection,
                "jobs.report",
                body,
                max_bytes=runtime.config.max_message_bytes,
                timeout=runtime.config.rpc_timeout_seconds,
            )
            return bool(answer.get("accepted"))
        except (PeerUnavailableError, JobStoreContended):
            return None
        except NetworkError as error:
            logger.warning("job report to %s failed: %s", origin, error)
            return None

    async def _renew(self, origin: str, jobs: list[Mapping[str, Any]]) -> None:
        runtime = self.runtime
        items = [[row["dispatch_id"], row["dispatch_generation"]] for row in jobs]
        try:
            if origin == runtime.node_id:
                answer = await anyio.to_thread.run_sync(
                    lambda: runtime.dispatch.renew(
                        caller=runtime.node_id,
                        items=[(item[0], item[1]) for item in items],
                        now=runtime.now(),
                    )
                )
            else:
                session = await runtime.peers.connect(origin)
                answer = await request(
                    session.connection,
                    "jobs.renew",
                    {"items": items},
                    max_bytes=runtime.config.max_message_bytes,
                    timeout=runtime.config.rpc_timeout_seconds,
                )
        except (NetworkError, JobStoreContended) as error:
            logger.debug("job renew to %s failed: %s", origin, error)
            return
        by_dispatch = {row["dispatch_id"]: row["id"] for row in jobs}
        for dispatch_id in answer.get("stale", ()):
            if dispatch_id in by_dispatch:
                self._release(origin, dispatch_id, "lost")
                await self._cancel_local(by_dispatch[dispatch_id], "The dispatch claim is stale.")
        for dispatch_id in answer.get("cancel", ()):
            if dispatch_id in by_dispatch:
                await self._cancel_local(by_dispatch[dispatch_id], "Cancelled by the origin node.")

    async def _cancel_local(self, job_id: str, reason: str) -> None:
        try:
            await anyio.to_thread.run_sync(lambda: self._jobs._store.cancel(job_id, reason=reason))
        except JobStoreContended:
            pass
        self._jobs._wake()


__all__ = [
    "DispatchClient",
    "DispatchStore",
    "LIVE",
    "MAX_RENEW_ITEMS",
    "MAX_RUNNER_OPERATIONS",
    "TERMINAL",
    "job_status_from_wire",
    "job_status_to_wire",
]
