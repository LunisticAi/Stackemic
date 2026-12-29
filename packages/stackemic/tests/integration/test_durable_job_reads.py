"""Read boundaries of durable jobs: self.job.read()."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import update
from stackemic import (
    POST,
    BaseModel,
    JobProtocolError,
    JobsConfig,
    SchemaManagementConfig,
    Session,
    Stack,
    Stackemic,
    job,
)
from stackemic.runtime.boot.assemble import initialize_runtime_on_startup
from stackemic.runtime.jobs.schema import JOB_CHECKPOINTS_TABLE

_reads: list[tuple[int, list[str], bool]] = []
_outside_sessions: list[Any] = []
_refusals: list[str] = []
_read_connections: list[Any] = []


class ReadProbe(Stack(BaseModel)):
    __tablename__ = "durable_read_probes"

    name: str
    seen: int = 0

    @POST("submit")
    def submit(self, name, *, key: str, operation: str = "read_twice") -> dict[str, str]:
        operations = {
            "read_twice": ReadProbe.read_on_each_attempt,
            "refusals": ReadProbe.write_in_read,
        }
        Session.add(ReadProbe(name=name))
        handle = self.jobs.enqueue(
            operations[operation], {"name": name}, idempotency_key=key, max_attempts=2
        )
        return {"job_id": handle.id}

    @job
    async def read_on_each_attempt(self, name) -> None:
        async with self.job.read() as db:
            rows = Session.query(ReadProbe).filter_by(name=name).all()
            _reads.append((self.job.attempt, [row.name for row in rows], db is Session.get()))
            _read_connections.append(db.connection().connection.driver_connection)
        _outside_sessions.append(Session.get())
        if self.job.attempt == 1:
            raise RuntimeError("retry me")
        async with self.job.checkpoint("mark", {"name": name}) as checkpoint:
            if checkpoint.apply:
                Session.query(ReadProbe).filter_by(name=name).one().seen += 1
        async with self.job.finish("succeeded", "done", {"name": name}):
            pass

    @job
    async def write_in_read(self, name) -> None:
        try:
            async with self.job.read():
                Session.query(ReadProbe).filter_by(name=name).one().seen = 99
                await Session.aflush()
        except Exception as exc:
            _refusals.append(f"flush: {exc}")
        try:
            async with self.job.read() as db:
                await asyncio.to_thread(db.execute, update(ReadProbe).values(seen=98))
        except Exception as exc:
            _refusals.append(f"core: {exc}")
        try:
            async with self.job.read():
                Session.commit()
        except JobProtocolError as exc:
            _refusals.append(f"commit: {exc}")
        try:
            async with self.job.read():
                self.jobs.enqueue(
                    ReadProbe.read_on_each_attempt, {"name": name}, idempotency_key="child"
                )
        except RuntimeError as exc:
            _refusals.append(f"enqueue: {exc}")
        async with self.job.checkpoint("after-reads", {"name": name}) as checkpoint:
            if checkpoint.apply:
                Session.query(ReadProbe).filter_by(name=name).one().seen = 1
        async with self.job.finish("succeeded", "done", {"name": name}):
            pass


@pytest.fixture(autouse=True)
def _reset() -> None:
    _reads.clear()
    _outside_sessions.clear()
    _refusals.clear()
    _read_connections.clear()


def _app(tmp_path: Path) -> Stackemic:
    from stackemic.databases import SQLite

    return Stackemic(
        "durable-job-reads-tests",
        stacks=[ReadProbe],
        # WAL keeps the polling reads of the test out of the way of the job store writes.
        database=SQLite(str(tmp_path / "jobs.db"), journal_mode="wal"),
        jobs=JobsConfig(
            poll_interval_seconds=0.01,
            lease_seconds=30,
            heartbeat_interval_seconds=0.05,
            retry_delay_seconds=0,
            sqlite_busy_timeout_seconds=0.01,
        ),
        policy_defaults={"auth": {"enabled": False}},
        debug_errors=False,
        project_root=tmp_path,
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
    )


async def _submit(app: Stackemic, *, name: str, operation: str) -> str:
    await initialize_runtime_on_startup(app)
    await app._managed_execution.start()
    try:
        result = await app.astack(ReadProbe).submit(name=name, key=name, operation=operation)
        return str(result["job_id"])
    finally:
        await app._managed_execution.stop()


def _checkpoint_kinds(app: Stackemic, job_id: str) -> list[tuple[str, str]]:
    with app.database_runtime.session_local() as session:
        rows = (
            session.execute(
                JOB_CHECKPOINTS_TABLE.select()
                .where(JOB_CHECKPOINTS_TABLE.c.job_id == job_id)
                .order_by(JOB_CHECKPOINTS_TABLE.c.sequence)
            )
            .mappings()
            .all()
        )
    return [(row["kind"], row["key"]) for row in rows]


def _seen(app: Stackemic, name: str) -> int:
    with app.database_runtime.session_local() as session:
        return session.query(ReadProbe).filter_by(name=name).one().seen


@pytest.mark.integration
def test_a_read_runs_on_every_attempt_and_records_no_checkpoint(tmp_path: Path) -> None:
    app = _app(tmp_path)

    async def run() -> str:
        job_id = await _submit(app, name="alpha", operation="read_twice")
        assert await app.jobs.run_once() is True
        assert app.jobs.get(job_id).state == "retry"
        assert await app.jobs.run_once() is True
        return job_id

    job_id = asyncio.run(run())

    assert app.jobs.get(job_id).state == "succeeded"
    assert _reads == [(1, ["alpha"], True), (2, ["alpha"], True)]
    assert _outside_sessions == [None, None]
    assert _checkpoint_kinds(app, job_id) == [("checkpoint", "mark"), ("terminal", "done")]
    assert _seen(app, "alpha") == 1
    # The pool gets each read connection back writable.
    assert [
        connection.execute("PRAGMA query_only").fetchone()[0] for connection in _read_connections
    ] == [0, 0]


@pytest.mark.integration
def test_a_read_refuses_writes_commits_and_child_jobs(tmp_path: Path) -> None:
    app = _app(tmp_path)

    async def run() -> str:
        job_id = await _submit(app, name="beta", operation="refusals")
        assert await app.jobs.run_once() is True
        return job_id

    job_id = asyncio.run(run())

    assert app.jobs.get(job_id).state == "succeeded"
    assert [refusal.split(":", 1)[0] for refusal in _refusals] == [
        "flush",
        "core",
        "commit",
        "enqueue",
    ]
    assert "readonly database" in _refusals[0]
    assert "readonly database" in _refusals[1]
    assert "self.job.read()" in _refusals[2]
    assert "self.job.read()" in _refusals[3]
    # The connection of the read writes again in the next boundary.
    assert _seen(app, "beta") == 1
    assert _checkpoint_kinds(app, job_id) == [("checkpoint", "after-reads"), ("terminal", "done")]
