from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path

import anyio
import pytest
from stackemic import BaseModel, Stack, Stackemic
from stackemic.core.errors import RequestTimeoutError, StackemicError
from stackemic.databases import SQLite


class ManagedSyncProbe(BaseModel):
    __tablename__ = "managed_sync_probes"

    def blocked(self, started: threading.Event, release: threading.Event) -> str:
        started.set()
        release.wait(timeout=10)
        return "released"

    async def peer(self) -> str:
        return "responsive"

    async def converts_cancellation(self) -> str:
        try:
            await anyio.sleep(1)
        except anyio.get_cancelled_exc_class():
            # A driver can report its cancelled operation as its own error.
            raise RuntimeError("connection reset during cancelled query") from None
        return "unreachable"

    def delayed_commit(
        self,
        started: threading.Event,
        release: threading.Event,
    ) -> str:
        def wait_before_commit() -> None:
            started.set()
            release.wait(timeout=2)

        self.transaction.before_commit(wait_before_commit)
        return "committed"

    def cooperative_write(self, marker: str) -> str:
        Path(marker).write_text("prepared", encoding="utf-8")
        time.sleep(0.2)
        Path(marker).write_text("failed" if self.cancelled else "completed", encoding="utf-8")
        return "written"


def _app(tmp_path: Path, *, timeout: float = 30.0) -> Stackemic:
    return Stackemic(
        "managed-sync-execution-tests",
        stacks=[Stack(ManagedSyncProbe)],
        database=SQLite(busy_timeout_seconds=timeout / 2),
        schema_management={"mode": "bootstrap"},
        request_timeout_seconds=timeout,
        shutdown_timeout_seconds=0.05,
        policy_defaults={"auth": {"enabled": False}},
        project_root=tmp_path,
        mode="dev",
    )


@pytest.mark.integration
def test_sync_private_handler_does_not_block_event_loop(tmp_path: Path) -> None:
    app = _app(tmp_path)

    async def run() -> None:
        started = threading.Event()
        release = threading.Event()
        watchdog = threading.Timer(5.0, release.set)
        await app._managed_execution.start()
        watchdog.start()
        task = asyncio.create_task(
            app._managed_execution.invoke_callable(
                ManagedSyncProbe.blocked,
                {"started": started, "release": release},
            )
        )
        try:
            await anyio.to_thread.run_sync(started.wait)
            peer = await app._managed_execution.invoke_callable(
                ManagedSyncProbe.peer,
                {},
            )
            assert started.is_set()
            assert peer == "responsive"
            assert not release.is_set()
            release.set()
            assert await task == "released"
        finally:
            release.set()
            watchdog.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await app._managed_execution.stop()

    asyncio.run(run())


@pytest.mark.integration
def test_sync_private_timeout_returns_before_handler_finishes_and_drains(
    tmp_path: Path,
) -> None:
    app = _app(tmp_path, timeout=0.05)

    async def run() -> None:
        started = threading.Event()
        release = threading.Event()
        stop_task: asyncio.Task[None] | None = None
        await app._managed_execution.start()
        try:
            with pytest.raises(StackemicError) as exc_info:
                await app._managed_execution.invoke_callable(
                    ManagedSyncProbe.blocked,
                    {"started": started, "release": release},
                )
            assert isinstance(exc_info.value, RequestTimeoutError)
            assert exc_info.value.status == 503
            assert exc_info.value.code == "request_timeout"
            assert started.is_set()
            assert not release.is_set()
            stop_task = asyncio.create_task(app._managed_execution.stop())
            with anyio.fail_after(1.0):
                await stop_task
            assert stop_task.done()
        finally:
            release.set()
            if stop_task is None:
                await app._managed_execution.stop()
            elif not stop_task.done():
                await stop_task

    asyncio.run(run())


@pytest.mark.integration
def test_sync_private_timeout_requests_cooperative_stop_without_interrupting(
    tmp_path: Path,
) -> None:
    app = _app(tmp_path, timeout=0.02)
    marker = tmp_path / "operation-state"

    async def run() -> None:
        await app._managed_execution.start()
        try:
            with pytest.raises(StackemicError) as exc_info:
                await app._managed_execution.invoke_callable(
                    ManagedSyncProbe.cooperative_write,
                    {"marker": str(marker)},
                )
            assert exc_info.value.code == "request_timeout"
            assert marker.read_text(encoding="utf-8") == "prepared"
            with anyio.fail_after(1.0):
                while marker.read_text(encoding="utf-8") == "prepared":
                    await anyio.sleep(0.01)
            assert marker.read_text(encoding="utf-8") == "failed"
        finally:
            await app._managed_execution.stop()

    asyncio.run(run())


@pytest.mark.integration
def test_handler_timeout_does_not_expire_during_transaction_commit(tmp_path: Path) -> None:
    app = _app(tmp_path, timeout=0.05)

    async def run() -> None:
        started = threading.Event()
        release = threading.Event()
        watchdog = threading.Timer(0.2, release.set)
        await app._managed_execution.start()
        watchdog.start()
        try:
            result = await app._managed_execution.invoke_callable(
                ManagedSyncProbe.delayed_commit,
                {"started": started, "release": release},
            )
            assert started.is_set()
            assert result == "committed"
        finally:
            release.set()
            watchdog.cancel()
            await app._managed_execution.stop()

    asyncio.run(run())


@pytest.mark.integration
def test_async_private_failure_from_deadline_cancellation_reports_timeout(
    tmp_path: Path,
) -> None:
    app = _app(tmp_path, timeout=0.05)

    async def run() -> None:
        await app._managed_execution.start()
        try:
            with pytest.raises(RequestTimeoutError) as exc_info:
                await app._managed_execution.invoke_callable(
                    ManagedSyncProbe.converts_cancellation,
                    {},
                )
            assert exc_info.value.status == 503
            assert exc_info.value.code == "request_timeout"
        finally:
            await app._managed_execution.stop()

    asyncio.run(run())
