"""Writes of async code on the serving loop.

A synchronous write warns and waits for the lock on the loop, or fails with
``SQLite(serving_loop_writes="refuse")``. ``await Session.aflush()``, ``await Session.acommit()``,
``await self.jobs.aenqueue()``, and the request commit wait in a worker thread while the loop serves.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
import time
import warnings
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import Context
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic, job
from stackemic.core.errors import ServingLoopWriteRefused, ServingLoopWriteWarning
from stackemic.databases import SQLite
from stackemic.plugins.sdk import (
    PluginContext,
    PluginContribution,
    PrivateMethodBinding,
    PrivateMethodInvoker,
)
from stackemic.runtime.jobs.config import JobsConfig
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

pytestmark = pytest.mark.integration

# A durable-job store transaction that holds the writer lock this long is the contention
# that a write of the serving loop must outwait without stopping the loop.
WRITER_HOLDS_SECONDS = 1.0


class AdmissionRecord(Stack(BaseModel)):
    __tablename__ = "admission_records"

    value: str

    async def admit(self, value: str) -> dict[str, Any]:
        record = AdmissionRecord(value=value)
        Session.add(record)
        await Session.aflush()
        return {"id": record.id}

    async def admit_with_flush(self, value: str) -> dict[str, Any]:
        record = AdmissionRecord(value=value)
        Session.add(record)
        Session.flush()
        return {"id": record.id}

    def admit_sync(self, value: str) -> dict[str, Any]:
        record = AdmissionRecord(value=value)
        Session.add(record)
        Session.flush()
        return {"id": record.id}


class _AdmissionPlugin:
    """Binds the private admission methods, as a run observer plugin does."""

    name = "admission"

    def __init__(self) -> None:
        self.private: PrivateMethodInvoker | None = None

    def _bind(self, private: PrivateMethodInvoker) -> None:
        self.private = private

    def build(self, ctx: PluginContext) -> PluginContribution:
        return PluginContribution(
            private_method_bindings=(
                PrivateMethodBinding(
                    methods=(
                        AdmissionRecord.admit,
                        AdmissionRecord.admit_with_flush,
                        AdmissionRecord.admit_sync,
                    ),
                    bind=self._bind,
                ),
            )
        )

    def require_private(self) -> PrivateMethodInvoker:
        assert self.private is not None
        return self.private


_PLUGINS: list[_AdmissionPlugin] = []


class LoopItem(Stack(BaseModel)):
    __tablename__ = "loop_items"

    value: str

    @POST
    async def create(self, value):
        Session.add(LoopItem(value=value))
        return {"value": value}

    @POST
    async def flush(self, value):
        Session.add(LoopItem(value=value))
        Session.flush()
        return {"value": value}

    @POST
    async def commit_now(self, value):
        Session.add(LoopItem(value=value))
        Session.commit()
        return {"value": value}

    @POST
    async def autoflush(self, value):
        Session.add(LoopItem(value=value))
        return {"count": Session.query(LoopItem).count()}

    @POST
    async def aflush(self, value):
        item = LoopItem(value=value)
        Session.add(item)
        await Session.aflush()
        return {"value": value, "id": item.id}

    @POST
    async def acommit(self, value):
        Session.add(LoopItem(value=value))
        await Session.acommit()
        return {"value": value}

    @POST
    async def admit(self, value):
        private = _PLUGINS[-1].require_private()
        # As a run observer does: a new task with an empty context on the server loop.
        return await asyncio.create_task(
            private.invoke(AdmissionRecord.admit, {"value": value}), context=Context()
        )

    @GET
    async def count(self):
        return {"count": Session.query(LoopItem).count()}


class JobProbe(Stack(BaseModel)):
    __tablename__ = "job_probes"

    @POST
    async def enqueue_now(self, key):
        handle = self.jobs.enqueue(JobProbe.background, {}, idempotency_key=key)
        return {"id": handle.id}

    @POST
    async def aenqueue_now(self, key):
        handle = await self.jobs.aenqueue(JobProbe.background, {}, idempotency_key=key)
        return {"id": handle.id}

    @job
    async def background(self) -> None:
        async with self.job.finish("succeeded", "done", {}):
            pass


def _runtime(
    tmp_path: Path,
    *,
    plugin: _AdmissionPlugin | None = None,
    with_jobs: bool = False,
    **options,
):
    plugins: list[Any] = []
    if plugin is not None:
        _PLUGINS.append(plugin)
        plugins.append(plugin)
    stacks: list[Any] = [LoopItem, AdmissionRecord]
    extra: dict[str, Any] = {}
    if with_jobs:
        stacks.append(JobProbe)
        extra["jobs"] = JobsConfig()
    return Stackemic(
        "sqlite-lock-wait",
        stacks=stacks,
        database=SQLite(str(tmp_path / "loop.db"), **options),
        plugins=plugins,
        **extra,
        mode="dev",
        schema_management={"mode": "bootstrap"},
        policy_defaults={"auth": {"enabled": False, "required": False}},
        project_root=tmp_path,
    )


def _values(runtime: Stackemic, model: type[Any]) -> list[str]:
    with runtime.database_runtime.session_local() as session:
        return [row.value for row in session.query(model).order_by(model.id).all()]


def _hold_writer_lock(path: Path) -> sqlite3.Connection:
    holder = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
    holder.execute("CREATE TABLE IF NOT EXISTS lock_holder (value TEXT)")
    holder.execute("BEGIN IMMEDIATE")
    holder.execute("INSERT INTO lock_holder (value) VALUES ('held')")
    return holder


@dataclass
class _Contended:
    result: Any
    waited: float
    read_status: int
    read_seconds: float
    done_during_read: bool


def _while_a_writer_holds_the_lock(
    client: TestClient, tmp_path: Path, send: Callable[[], Any]
) -> _Contended:
    """Run ``send`` while another connection holds the write lock, and read meanwhile."""

    holder = _hold_writer_lock(tmp_path / "loop.db")
    releaser = threading.Timer(WRITER_HOLDS_SECONDS, holder.commit)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            releaser.start()
            started = time.monotonic()
            write = pool.submit(send)
            time.sleep(0.15)
            read_started = time.monotonic()
            read = client.get("/loop_items/count")
            read_seconds = time.monotonic() - read_started
            done_during_read = write.done()
            result = write.result(timeout=10)
            waited = time.monotonic() - started
        releaser.join()
    finally:
        releaser.cancel()
        holder.close()
    return _Contended(result, waited, read.status_code, read_seconds, done_during_read)


def _assert_the_loop_served_during_the_wait(outcome: _Contended) -> None:
    assert outcome.waited >= WRITER_HOLDS_SECONDS - 0.1
    assert outcome.read_status == 200
    assert not outcome.done_during_read
    assert outcome.read_seconds < 0.3


def _post_while_a_writer_holds_the_lock(
    client: TestClient, tmp_path: Path, send: Callable[[], Any]
) -> tuple[Any, float, list[warnings.WarningMessage]]:
    """Run ``send`` while another connection holds the write lock, and record its warnings."""

    holder = _hold_writer_lock(tmp_path / "loop.db")
    releaser = threading.Timer(WRITER_HOLDS_SECONDS, holder.commit)
    try:
        releaser.start()
        started = time.monotonic()
        with pytest.warns(ServingLoopWriteWarning) as caught:
            result = send()
        waited = time.monotonic() - started
        releaser.join()
    finally:
        releaser.cancel()
        holder.close()
    loop_writes = [w for w in caught if issubclass(w.category, ServingLoopWriteWarning)]
    return result, waited, loop_writes


@pytest.mark.parametrize("route", ["flush", "commit_now", "autoflush"])
def test_a_synchronous_write_in_an_async_endpoint_warns_and_waits_for_a_writer(
    tmp_path: Path, route: str
) -> None:
    runtime = _runtime(tmp_path, journal_mode="wal", busy_timeout_seconds=30)
    with TestClient(runtime.app) as client:
        response, waited, loop_writes = _post_while_a_writer_holds_the_lock(
            client,
            tmp_path,
            lambda: client.post(f"/loop_items/{route}", json={"value": route}),
        )

    assert response.status_code == 201, response.text
    assert waited >= WRITER_HOLDS_SECONDS - 0.1
    [warning] = loop_writes
    assert Path(warning.filename) == Path(__file__)
    assert "INSERT INTO loop_items" in str(warning.message)
    assert _values(runtime, LoopItem) == [route]


@pytest.mark.parametrize("route", ["flush", "commit_now", "autoflush"])
def test_refuse_mode_refuses_a_synchronous_write_in_an_async_endpoint(
    tmp_path: Path, route: str
) -> None:
    runtime = _runtime(tmp_path, busy_timeout_seconds=5, serving_loop_writes="refuse")
    with TestClient(runtime.app, raise_server_exceptions=False) as client:
        response = client.post(f"/loop_items/{route}", json={"value": route})

    assert response.status_code == 500, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "serving_loop_write_refused"
    assert f"LoopItem.{route}" in detail["message"]
    assert "INSERT INTO loop_items" in detail["message"]
    assert "await Session.aflush()" in detail["message"]
    assert _values(runtime, LoopItem) == []


def test_a_refused_write_does_not_wait_for_the_lock_holder(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    runtime = _runtime(tmp_path, busy_timeout_seconds=5, serving_loop_writes="refuse")
    caplog.set_level(logging.WARNING, logger="stackemic.databases.sqlite")
    with TestClient(runtime.app, raise_server_exceptions=False) as client:
        holder = _hold_writer_lock(tmp_path / "loop.db")
        try:
            started = time.monotonic()
            response = client.post("/loop_items/flush", json={"value": "blocked"})
            waited = time.monotonic() - started
        finally:
            holder.rollback()
            holder.close()

    assert response.status_code == 500, response.text
    assert response.json()["detail"]["code"] == "serving_loop_write_refused"
    assert waited < 0.5
    assert not [r for r in caplog.records if "database is locked" in r.getMessage()]


@pytest.mark.parametrize("route", ["create", "aflush", "acommit"])
def test_an_async_endpoint_write_waits_for_a_writer_while_the_loop_serves(
    tmp_path: Path, route: str
) -> None:
    runtime = _runtime(tmp_path, journal_mode="wal", busy_timeout_seconds=30)
    with TestClient(runtime.app) as client:
        outcome = _while_a_writer_holds_the_lock(
            client,
            tmp_path,
            lambda: client.post(f"/loop_items/{route}", json={"value": route}),
        )

    assert outcome.result.status_code == 201, outcome.result.text
    _assert_the_loop_served_during_the_wait(outcome)
    assert _values(runtime, LoopItem) == [route]


def test_a_private_async_method_invoked_on_the_loop_writes_while_a_writer_holds_the_lock(
    tmp_path: Path,
) -> None:
    plugin = _AdmissionPlugin()
    runtime = _runtime(tmp_path, plugin=plugin, journal_mode="wal", busy_timeout_seconds=30)
    with TestClient(runtime.app) as client:
        outcome = _while_a_writer_holds_the_lock(
            client,
            tmp_path,
            lambda: client.post("/loop_items/admit", json={"value": "run-1"}),
        )

    assert outcome.result.status_code == 201, outcome.result.text
    assert outcome.result.json()["id"]
    _assert_the_loop_served_during_the_wait(outcome)
    assert _values(runtime, AdmissionRecord) == ["run-1"]


def test_a_synchronous_flush_in_a_private_async_method_warns_and_writes(tmp_path: Path) -> None:
    plugin = _AdmissionPlugin()
    runtime = _runtime(tmp_path, plugin=plugin, busy_timeout_seconds=5)
    with TestClient(runtime.app):
        with pytest.warns(ServingLoopWriteWarning) as caught:
            result = plugin.require_private().run(
                AdmissionRecord.admit_with_flush, {"value": "run-2"}
            )

    assert result["id"]
    [warning] = [w for w in caught if issubclass(w.category, ServingLoopWriteWarning)]
    assert Path(warning.filename) == Path(__file__)
    assert _values(runtime, AdmissionRecord) == ["run-2"]


def test_refuse_mode_refuses_a_synchronous_flush_in_a_private_async_method(
    tmp_path: Path,
) -> None:
    plugin = _AdmissionPlugin()
    runtime = _runtime(
        tmp_path, plugin=plugin, busy_timeout_seconds=5, serving_loop_writes="refuse"
    )
    with TestClient(runtime.app):
        with pytest.raises(ServingLoopWriteRefused, match="AdmissionRecord.admit_with_flush"):
            plugin.require_private().run(AdmissionRecord.admit_with_flush, {"value": "run-2"})

    assert _values(runtime, AdmissionRecord) == []


def test_a_synchronous_private_method_waits_for_a_writer_in_a_worker_thread(
    tmp_path: Path,
) -> None:
    plugin = _AdmissionPlugin()
    runtime = _runtime(tmp_path, plugin=plugin, journal_mode="wal", busy_timeout_seconds=30)
    with TestClient(runtime.app) as client:
        outcome = _while_a_writer_holds_the_lock(
            client,
            tmp_path,
            lambda: plugin.require_private().run(AdmissionRecord.admit_sync, {"value": "run-3"}),
        )

    assert outcome.result["id"]
    _assert_the_loop_served_during_the_wait(outcome)
    assert _values(runtime, AdmissionRecord) == ["run-3"]


def _job_ids(runtime: Stackemic) -> list[str]:
    with runtime.database_runtime.session_local() as session:
        return [row[0] for row in session.execute(text("SELECT id FROM _stackemic_jobs"))]


def test_jobs_enqueue_in_an_async_endpoint_warns_and_writes_the_job_row(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, with_jobs=True, journal_mode="wal", busy_timeout_seconds=30)
    with TestClient(runtime.app) as client:
        response, waited, loop_writes = _post_while_a_writer_holds_the_lock(
            client,
            tmp_path,
            lambda: client.post("/job_probes/enqueue_now", json={"key": "k-0"}),
        )

    assert response.status_code == 201, response.text
    assert waited >= WRITER_HOLDS_SECONDS - 0.1
    [warning] = loop_writes
    assert Path(warning.filename) == Path(__file__)
    assert "_stackemic_jobs" in str(warning.message)
    assert "await self.jobs.aenqueue(" in str(warning.message)
    assert _job_ids(runtime) == [response.json()["id"]]


def test_refuse_mode_refuses_jobs_enqueue_in_an_async_endpoint_and_names_aenqueue(
    tmp_path: Path,
) -> None:
    runtime = _runtime(
        tmp_path, with_jobs=True, busy_timeout_seconds=5, serving_loop_writes="refuse"
    )
    with TestClient(runtime.app, raise_server_exceptions=False) as client:
        response = client.post("/job_probes/enqueue_now", json={"key": "k-1"})

    assert response.status_code == 500, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "serving_loop_write_refused"
    assert "await self.jobs.aenqueue(" in detail["message"]
    assert _job_ids(runtime) == []


def test_jobs_aenqueue_waits_for_a_writer_while_the_loop_serves(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, with_jobs=True, journal_mode="wal", busy_timeout_seconds=30)
    with TestClient(runtime.app) as client:
        outcome = _while_a_writer_holds_the_lock(
            client,
            tmp_path,
            lambda: client.post("/job_probes/aenqueue_now", json={"key": "k-2"}),
        )
        again = client.post("/job_probes/aenqueue_now", json={"key": "k-2"})

    assert outcome.result.status_code == 201, outcome.result.text
    _assert_the_loop_served_during_the_wait(outcome)
    job_id = outcome.result.json()["id"]
    assert again.json() == {"id": job_id}
    assert _job_ids(runtime) == [job_id]
