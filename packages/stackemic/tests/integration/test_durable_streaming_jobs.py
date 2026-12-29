from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest
from stackemic import POST, BaseModel, JobsConfig, Session, Stack, Stackemic, job
from stackemic.runtime.boot.assemble import initialize_runtime_on_startup

_provider_started: asyncio.Event | None = None
_provider_release: asyncio.Event | None = None
_provider_closed = False
_outside_session = object()


class StreamingRun(Stack(BaseModel)):
    __tablename__ = "streaming_runs"

    run_id: str
    output: str = ""

    @POST
    def start(self, run_id) -> dict[str, str]:
        Session.add(StreamingRun(run_id=run_id, output=""))
        handle = self.jobs.enqueue(
            StreamingRun.process,
            {"run_id": run_id},
            idempotency_key=f"stream:{run_id}",
        )
        return {"job_id": handle.id}

    @job
    async def process(self, run_id) -> None:
        global _provider_closed, _outside_session

        async def provider():
            global _provider_closed
            try:
                assert _provider_started is not None
                assert _provider_release is not None
                _provider_started.set()
                await _provider_release.wait()
                yield "delta"
            finally:
                _provider_closed = True

        _outside_session = Session.get()
        async for delta in provider():
            async with self.job.checkpoint("delta:1", {"offset": 1}) as checkpoint:
                if checkpoint.apply:
                    row = Session.query(StreamingRun).filter_by(run_id=run_id).one()
                    row.output += delta
        async with self.job.finish("succeeded", "terminal:succeeded", {"offset": 1}):
            pass


def _app(tmp_path: Path) -> Stackemic:
    from stackemic.databases import SQLite

    app = Stackemic(
        "streaming-jobs",
        stacks=[StreamingRun],
        database=SQLite(str(tmp_path / "streaming.db")),
        jobs=JobsConfig(
            lease_seconds=5,
            heartbeat_interval_seconds=0.05,
            poll_interval_seconds=0.01,
        ),
        policy_defaults={"auth": {"enabled": False}},
        project_root=tmp_path,
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )
    return app


@pytest.mark.integration
def test_provider_silence_has_no_session_heartbeat_prevents_reclaim_and_writer_runs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    global _provider_started, _provider_release, _provider_closed, _outside_session
    _provider_started = asyncio.Event()
    _provider_release = asyncio.Event()
    _provider_closed = False
    _outside_session = object()
    app = _app(tmp_path)
    heartbeat_observed: asyncio.Event | None = None
    runtime_loop: asyncio.AbstractEventLoop | None = None
    lease_window: tuple[float, float] | None = None
    original_heartbeat = app.jobs._store.heartbeat

    def observe_heartbeat(claim: Any, **kwargs: Any) -> float:
        nonlocal lease_window
        renewed_until = original_heartbeat(claim, **kwargs)
        lease_window = (claim.lease_expires_at, renewed_until)
        assert heartbeat_observed is not None
        assert runtime_loop is not None
        runtime_loop.call_soon_threadsafe(heartbeat_observed.set)
        return renewed_until

    monkeypatch.setattr(app.jobs._store, "heartbeat", observe_heartbeat)

    async def run() -> str:
        nonlocal heartbeat_observed, runtime_loop
        runtime_loop = asyncio.get_running_loop()
        heartbeat_observed = asyncio.Event()
        await initialize_runtime_on_startup(app)
        await app._managed_execution.start()
        try:
            result = await app.astack(StreamingRun).start(run_id="run-1")
            job_id = result["job_id"]
        finally:
            await app._managed_execution.stop()
        worker = asyncio.create_task(app.jobs.run_once())
        assert _provider_started is not None
        await asyncio.wait_for(_provider_started.wait(), timeout=10)
        await asyncio.wait_for(heartbeat_observed.wait(), timeout=10)
        assert lease_window is not None
        initial_expiry, renewed_expiry = lease_window
        assert renewed_expiry > initial_expiry
        renewal_window = renewed_expiry - initial_expiry
        simulated_time_after_initial_lease = initial_expiry + renewal_window / 10
        assert simulated_time_after_initial_lease > time.time()
        assert (
            app.jobs._store.claim(
                worker_id="replacement",
                lease_seconds=1,
                now=simulated_time_after_initial_lease,
            )
            is None
        )

        def write_concurrent_run() -> None:
            with app.database_runtime.session_local() as session:
                session.add(StreamingRun(run_id="concurrent", output=""))
                session.commit()

        # The job runs on this loop, a serving loop, so the concurrent write runs in a thread.
        await asyncio.to_thread(write_concurrent_run)
        assert _provider_release is not None
        _provider_release.set()
        await worker
        return str(job_id)

    job_id = asyncio.run(run())
    assert _outside_session is None
    assert _provider_closed is True
    assert app.jobs.get(job_id).state == "succeeded"
    with app.database_runtime.session_local() as session:
        assert session.query(StreamingRun).filter_by(run_id="run-1", output="delta").one()
        assert session.query(StreamingRun).filter_by(run_id="concurrent").one()
