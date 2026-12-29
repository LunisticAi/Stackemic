from __future__ import annotations

import asyncio
import logging
import threading
import time
from dataclasses import replace
from unittest.mock import MagicMock

import anyio
import pytest
from stackemic.adapters.sdk import RuntimeBindings
from stackemic.core.contracts.config import ConfigGraph, RouteOptions, RouteSpec
from stackemic.core.errors import ExecutionCancelledError, RequestTimeoutError
from stackemic.core.execution.contracts import ExecutionRequest
from stackemic.core.execution.policies.engine import PolicyEngine
from stackemic.core.session import Session
from stackemic.runtime.serve.execution import RouteExecutor


class _ThreadSession:
    def __init__(
        self,
        calls: list[tuple[str, int]],
        *,
        closed: threading.Event | None = None,
    ) -> None:
        self.calls = calls
        self.closed = closed

    def close(self) -> None:
        self.calls.append(("close", threading.get_ident()))
        if self.closed is not None:
            self.closed.set()

    def commit(self) -> None:
        self.calls.append(("commit", threading.get_ident()))

    def rollback(self) -> None:
        self.calls.append(("rollback", threading.get_ident()))


def _executor(
    handler,
    calls,
    *,
    timeout: float = 30.0,
    max_concurrency: int | None = None,
    sync_worker_limit: int = 64,
    session_closed: threading.Event | None = None,
) -> tuple[RouteExecutor, RouteSpec]:
    policies = (
        {"resilience": {"enabled": True, "max_concurrency": max_concurrency}}
        if max_concurrency is not None
        else {}
    )
    route = RouteSpec(
        id="Thread:POST:/thread",
        owner="Thread",
        path="/thread",
        http_method="POST",
        method_name="run",
        handler=handler,
        options=RouteOptions(policies=policies),
    )
    config = ConfigGraph()
    config._handlers[route.id] = handler
    session = _ThreadSession(calls, closed=session_closed)

    def session_dependency():
        calls.append(("acquire", threading.get_ident()))
        return session

    executor = RouteExecutor(
        config,
        RuntimeBindings(
            session_dependency=session_dependency,
            policy_engine=PolicyEngine.with_defaults(),
            events_api=MagicMock(),
            audit_api=MagicMock(),
            handler_wrappers=(),
            error_mapper=None,
            request_timeout_seconds=timeout,
            sync_worker_limit=sync_worker_limit,
            backend_name="sqlite",
        ),
        default_max_body_bytes=1024,
        app_ref=MagicMock(name="thread-app"),
    )
    return executor, route


@pytest.mark.asyncio
async def test_sync_session_handler_commit_and_close_share_worker_thread() -> None:
    calls: list[tuple[str, int]] = []
    event_loop_thread = threading.get_ident()

    def handler(self):
        calls.append(("handler", threading.get_ident()))
        return {"ok": True}

    executor, route = _executor(handler, calls)
    result = await executor.execute(ExecutionRequest(route_spec=route, payload={}))

    assert result.status == 201
    assert [name for name, _thread in calls] == ["acquire", "handler", "commit", "close"]
    lifecycle_threads = {thread for _name, thread in calls}
    assert len(lifecycle_threads) == 1
    assert event_loop_thread not in lifecycle_threads


@pytest.mark.asyncio
async def test_sync_timeout_returns_promptly_then_rolls_back_on_worker() -> None:
    calls: list[tuple[str, int]] = []
    started = threading.Event()
    release = threading.Event()
    closed = threading.Event()

    def handler(self):
        calls.append(("handler", threading.get_ident()))
        started.set()
        release.wait(timeout=10)
        return {"late": True}

    executor, route = _executor(
        handler,
        calls,
        timeout=0.02,
        session_closed=closed,
    )
    watchdog = threading.Timer(5, release.set)
    watchdog.start()
    task = asyncio.create_task(executor.execute(ExecutionRequest(route_spec=route, payload={})))
    await asyncio.wait_for(anyio.to_thread.run_sync(started.wait), timeout=10)
    result = await task

    assert result.status == 503
    assert not release.is_set()
    release.set()
    await asyncio.wait_for(anyio.to_thread.run_sync(closed.wait), timeout=10)
    watchdog.cancel()
    assert "commit" not in [name for name, _thread in calls]
    assert "rollback" in [name for name, _thread in calls]
    assert "close" in [name for name, _thread in calls]


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit_only", [False, True], ids=["managed", "explicit"])
async def test_a_deadline_during_the_end_of_a_call_keeps_its_result(
    explicit_only: bool, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[tuple[str, int]] = []

    def handler(self):
        return {"ok": True}

    executor, route = _executor(handler, calls, timeout=0.5)
    if explicit_only:
        # A GET route commits only through an explicit Session.commit().
        route = replace(route, http_method="GET")
    session = executor.bindings.session_dependency()
    slow_step = "close" if explicit_only else "commit"
    step = getattr(session, slow_step)

    def slowly() -> None:
        time.sleep(0.8)
        step()

    setattr(session, slow_step, slowly)
    executor._bindings = replace(executor.bindings, session_dependency=lambda: session)

    with caplog.at_level(logging.WARNING):
        result = await executor.execute(ExecutionRequest(route_spec=route, payload={}))

    assert (result.status, result.data) == (200 if explicit_only else 201, {"ok": True})
    names = [name for name, _thread in calls]
    assert names.count("commit") == (0 if explicit_only else 1)
    assert "rollback" not in names
    assert "stackemic.sync_workers.detached" not in caplog.text


@pytest.mark.asyncio
async def test_a_deadline_during_the_last_flush_rolls_back() -> None:
    calls: list[tuple[str, int]] = []
    flushing = threading.Event()
    release = threading.Event()
    closed = threading.Event()

    def handler(self):
        return {"ok": True}

    executor, route = _executor(handler, calls, timeout=0.5, session_closed=closed)
    session = executor.bindings.session_dependency()

    def flush() -> None:
        flushing.set()
        release.wait(timeout=10)

    session.flush = flush
    executor._bindings = replace(executor.bindings, session_dependency=lambda: session)
    result = await executor.execute(ExecutionRequest(route_spec=route, payload={}))

    assert flushing.is_set()
    assert result.status == 503
    assert isinstance(result.error, RequestTimeoutError)
    release.set()
    await asyncio.wait_for(anyio.to_thread.run_sync(closed.wait), timeout=5)
    names = [name for name, _thread in calls]
    assert "commit" not in names and "rollback" in names


@pytest.mark.asyncio
async def test_timed_out_sync_worker_holds_route_capacity_until_cleanup() -> None:
    calls: list[tuple[str, int]] = []
    handler_calls = 0

    def handler(self):
        nonlocal handler_calls
        handler_calls += 1
        calls.append(("handler", threading.get_ident()))
        if handler_calls == 1:
            time.sleep(0.12)
        return {"call": handler_calls}

    executor, route = _executor(
        handler,
        calls,
        timeout=0.02,
        max_concurrency=1,
    )

    timed_out = await executor.execute(ExecutionRequest(route_spec=route, payload={}))
    blocked = await executor.execute(ExecutionRequest(route_spec=route, payload={}))

    assert timed_out.status == 503
    assert blocked.status == 503
    assert handler_calls == 1

    await anyio.sleep(0.15)
    executor._bindings = replace(executor._bindings, request_timeout_seconds=1.0)
    recovered = await executor.execute(ExecutionRequest(route_spec=route, payload={}))

    assert recovered.status == 201
    assert handler_calls == 2


@pytest.mark.asyncio
async def test_cancelled_sync_request_rolls_back_on_worker() -> None:
    calls: list[tuple[str, int]] = []
    started = threading.Event()
    release = threading.Event()

    def handler(self):
        calls.append(("handler", threading.get_ident()))
        started.set()
        release.wait(timeout=2)
        return {"late": True}

    executor, route = _executor(handler, calls)
    task = asyncio.create_task(executor.execute(ExecutionRequest(route_spec=route, payload={})))
    await anyio.to_thread.run_sync(started.wait)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    release.set()
    await anyio.sleep(0.05)
    assert "commit" not in [name for name, _thread in calls]
    assert "rollback" in [name for name, _thread in calls]
    assert "close" in [name for name, _thread in calls]


@pytest.mark.asyncio
async def test_cooperative_sync_handler_stops_at_check_and_runs_cleanup() -> None:
    calls: list[tuple[str, int]] = []
    cleanup: list[str] = []
    stopped = threading.Event()
    invocations = 0

    def handler(self):
        nonlocal invocations
        invocations += 1
        if invocations == 1:
            try:
                while True:
                    self.raise_if_cancelled()
                    time.sleep(0.001)
            except Exception as exc:
                cleanup.append(type(exc).__name__)
                raise
            finally:
                stopped.set()
        return {"recovered": True}

    executor, route = _executor(handler, calls, timeout=0.02, max_concurrency=1)

    timed_out = await executor.execute(ExecutionRequest(route_spec=route, payload={}))
    await asyncio.wait_for(anyio.to_thread.run_sync(stopped.wait), timeout=10)
    await _wait_for_idle_workers(executor)
    executor._bindings = replace(executor._bindings, request_timeout_seconds=1.0)
    recovered = await executor.execute(ExecutionRequest(route_spec=route, payload={}))

    assert timed_out.status == 503
    assert cleanup == ["RequestTimeoutError"]
    assert recovered.status == 201
    assert recovered.data == {"recovered": True}


@pytest.mark.asyncio
async def test_timed_out_sync_handler_is_never_interrupted_between_steps(tmp_path) -> None:
    calls: list[tuple[str, int]] = []
    first = tmp_path / "first-step"
    second = tmp_path / "second-step"
    finished = threading.Event()

    def handler(self):
        try:
            first.write_text("done", encoding="utf-8")
            time.sleep(0.08)
            second.write_text("done", encoding="utf-8")
        finally:
            finished.set()
        return {"late": True}

    executor, route = _executor(handler, calls, timeout=0.01)

    result = await executor.execute(ExecutionRequest(route_spec=route, payload={}))
    await asyncio.wait_for(anyio.to_thread.run_sync(finished.wait), timeout=10)

    assert result.status == 503
    assert result.error.details == {
        "operation": "Thread.run",
        "timeout_seconds": 0.01,
        "execution": "detached",
    }
    assert "Thread.run" in str(result.error)
    assert first.exists()
    assert second.exists()
    assert "commit" not in [name for name, _thread in calls]
    await _wait_for_idle_workers(executor)
    assert "rollback" in [name for name, _thread in calls]


@pytest.mark.asyncio
async def test_timed_out_checkpoint_handler_reaches_final_state(tmp_path) -> None:
    calls: list[tuple[str, int]] = []
    state = tmp_path / "operation-state"
    finished = threading.Event()

    def handler(self):
        state.write_text("prepared", encoding="utf-8")
        try:
            time.sleep(0.05)
            self.raise_if_cancelled()
            state.write_text("completed", encoding="utf-8")
        except Exception:
            state.write_text("failed", encoding="utf-8")
            raise
        finally:
            finished.set()
        return {"state": "completed"}

    executor, route = _executor(handler, calls, timeout=0.01)

    result = await executor.execute(ExecutionRequest(route_spec=route, payload={}))
    await asyncio.wait_for(anyio.to_thread.run_sync(finished.wait), timeout=10)

    assert result.status == 503
    assert state.read_text(encoding="utf-8") == "failed"


@pytest.mark.asyncio
async def test_cancelled_sync_request_signals_handler_and_never_commits() -> None:
    calls: list[tuple[str, int]] = []
    started = threading.Event()
    observed: list[bool] = []
    finished = threading.Event()

    def handler(self):
        started.set()
        for _ in range(1000):
            if self.cancelled:
                break
            time.sleep(0.001)
        observed.append(self.cancelled)
        finished.set()
        return {"late": True}

    executor, route = _executor(handler, calls)
    task = asyncio.create_task(executor.execute(ExecutionRequest(route_spec=route, payload={})))
    await anyio.to_thread.run_sync(started.wait)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    await asyncio.wait_for(anyio.to_thread.run_sync(finished.wait), timeout=10)
    await _wait_for_idle_workers(executor)
    assert observed == [True]
    assert "commit" not in [name for name, _thread in calls]
    assert "rollback" in [name for name, _thread in calls]


@pytest.mark.asyncio
async def test_timed_out_explicit_commit_is_refused_and_rolled_back() -> None:
    calls: list[tuple[str, int]] = []
    callbacks: list[str] = []
    refused: list[type[BaseException]] = []
    finished = threading.Event()

    def handler(self):
        self.transaction.before_commit(lambda: callbacks.append("before_commit"))
        try:
            time.sleep(0.05)
            Session.commit()
        except BaseException as exc:
            refused.append(type(exc))
            raise
        finally:
            finished.set()
        return {"late": True}

    executor, route = _executor(handler, calls, timeout=0.01)

    result = await executor.execute(ExecutionRequest(route_spec=route, payload={}))
    await asyncio.wait_for(anyio.to_thread.run_sync(finished.wait), timeout=10)
    await _wait_for_idle_workers(executor)

    assert result.status == 503
    assert refused == [RequestTimeoutError]
    assert callbacks == []
    names = [name for name, _thread in calls]
    assert "commit" not in names
    assert "rollback" in names
    assert names[-1] == "close"


@pytest.mark.asyncio
async def test_cancelled_explicit_commit_is_refused_and_rolled_back() -> None:
    calls: list[tuple[str, int]] = []
    started = threading.Event()
    stop_observed = threading.Event()
    refused: list[type[BaseException]] = []
    finished = threading.Event()

    def handler(self):
        started.set()
        try:
            stop_observed.wait(timeout=5)
            Session.commit()
        except BaseException as exc:
            refused.append(type(exc))
            raise
        finally:
            finished.set()
        return {"late": True}

    executor, route = _executor(handler, calls)
    task = asyncio.create_task(executor.execute(ExecutionRequest(route_spec=route, payload={})))
    await anyio.to_thread.run_sync(started.wait)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    stop_observed.set()

    await asyncio.wait_for(anyio.to_thread.run_sync(finished.wait), timeout=10)
    await _wait_for_idle_workers(executor)
    assert refused == [ExecutionCancelledError]
    names = [name for name, _thread in calls]
    assert "commit" not in names
    assert "rollback" in names


@pytest.mark.asyncio
async def test_swallowed_explicit_commit_refusal_still_rolls_back() -> None:
    calls: list[tuple[str, int]] = []
    finished = threading.Event()

    def handler(self):
        try:
            time.sleep(0.05)
            try:
                Session.commit()
            except Exception:
                pass
        finally:
            finished.set()
        return {"late": True}

    executor, route = _executor(handler, calls, timeout=0.01)

    result = await executor.execute(ExecutionRequest(route_spec=route, payload={}))
    await asyncio.wait_for(anyio.to_thread.run_sync(finished.wait), timeout=10)
    await _wait_for_idle_workers(executor)

    assert result.status == 503
    names = [name for name, _thread in calls]
    assert "commit" not in names
    assert "rollback" in names
    assert names[-1] == "close"


@pytest.mark.asyncio
async def test_late_explicit_route_without_commit_rolls_back() -> None:
    calls: list[tuple[str, int]] = []
    finished = threading.Event()

    def handler(self):
        try:
            time.sleep(0.05)
        finally:
            finished.set()
        return {"late": True}

    executor, route = _executor(handler, calls, timeout=0.01)

    result = await executor.execute(ExecutionRequest(route_spec=route, payload={}))
    await asyncio.wait_for(anyio.to_thread.run_sync(finished.wait), timeout=10)
    await _wait_for_idle_workers(executor)

    assert result.status == 503
    names = [name for name, _thread in calls]
    assert "commit" not in names
    assert "rollback" in names


@pytest.mark.asyncio
async def test_explicit_commit_before_deadline_commits_once() -> None:
    calls: list[tuple[str, int]] = []
    callbacks: list[str] = []

    def handler(self):
        self.transaction.before_commit(lambda: callbacks.append("before_commit"))
        Session.commit()
        return {"ok": True}

    executor, route = _executor(handler, calls)
    result = await executor.execute(ExecutionRequest(route_spec=route, payload={}))

    assert result.status == 201
    assert callbacks == ["before_commit"]
    assert [name for name, _thread in calls].count("commit") == 2


def test_endpoint_context_reports_remaining_time_without_cancellation() -> None:
    from stackemic.core.context.endpoint import EndpointContext

    context = EndpointContext(app=None, request=None, route_spec=MagicMock())

    assert context.cancelled is False
    assert context.remaining_seconds is None
    context.raise_if_cancelled()


@pytest.mark.asyncio
async def test_sync_worker_shutdown_is_bounded_for_blocked_native_wait() -> None:
    calls: list[tuple[str, int]] = []
    started = threading.Event()
    release = threading.Event()

    def handler(self):
        started.set()
        release.wait(timeout=2)
        return {"late": True}

    executor, route = _executor(handler, calls, timeout=0.01)
    await executor.execute(ExecutionRequest(route_spec=route, payload={}))
    assert started.is_set()

    began = time.monotonic()
    await executor.shutdown(timeout=0.02)
    elapsed = time.monotonic() - began
    release.set()

    assert elapsed < 0.08


@pytest.mark.asyncio
async def test_sync_worker_shutdown_requests_cooperative_stop() -> None:
    calls: list[tuple[str, int]] = []
    started = threading.Event()
    cleanup: list[str] = []
    finished = threading.Event()

    def handler(self):
        started.set()
        try:
            while True:
                self.raise_if_cancelled()
                time.sleep(0.001)
        except Exception as exc:
            cleanup.append(type(exc).__name__)
            raise
        finally:
            finished.set()

    executor, route = _executor(handler, calls)
    task = asyncio.create_task(executor.execute(ExecutionRequest(route_spec=route, payload={})))
    await anyio.to_thread.run_sync(started.wait)

    await executor.shutdown(timeout=1)
    await asyncio.wait_for(anyio.to_thread.run_sync(finished.wait), timeout=10)
    result = await task

    assert cleanup == ["ExecutionCancelledError"]
    assert result.status == 503
    assert result.error.code == "execution_cancelled"
    assert executor.sync_worker_snapshot()["active"] == 0


@pytest.mark.asyncio
async def test_repeated_timeouts_are_bounded_by_sync_worker_limit() -> None:
    calls: list[tuple[str, int]] = []
    release = threading.Event()

    def handler(self):
        release.wait(timeout=2)
        return {"late": True}

    executor, route = _executor(
        handler,
        calls,
        timeout=0.01,
        sync_worker_limit=1,
    )

    timed_out = await executor.execute(ExecutionRequest(route_spec=route, payload={}))
    detached = executor.sync_worker_snapshot()
    exhausted = await executor.execute(ExecutionRequest(route_spec=route, payload={}))
    release.set()
    await _wait_for_idle_workers(executor)

    assert timed_out.status == 503
    assert detached["limit"] == 1
    assert detached["active"] == 1
    assert detached["detached"] == 1
    assert detached["oldest_detached_seconds"] >= 0
    assert exhausted.status == 503
    assert exhausted.error.code == "concurrency_limit_exceeded"
    assert executor.sync_worker_snapshot() == {
        "limit": 1,
        "active": 0,
        "detached": 0,
        "oldest_detached_seconds": None,
    }


@pytest.mark.asyncio
async def test_a_detached_worker_is_logged_with_its_operation_and_stack(caplog) -> None:
    calls: list[tuple[str, int]] = []
    release = threading.Event()

    def blocked_handler(self):
        release.wait(timeout=2)
        return {"late": True}

    executor, route = _executor(blocked_handler, calls, timeout=0.01)
    with caplog.at_level(logging.WARNING):
        result = await executor.execute(ExecutionRequest(route_spec=route, payload={}))
    release.set()
    await _wait_for_idle_workers(executor)

    assert result.status == 503
    [record] = [
        r for r in caplog.records if r.getMessage().startswith("stackemic.sync_workers.detached")
    ]
    assert record.operation == "Thread.run"
    assert record.reason == "deadline"
    assert "blocked_handler" in record.stack
    assert "Thread.run" in record.getMessage()
    assert "blocked_handler" in record.getMessage()


@pytest.mark.asyncio
async def test_shutdown_incomplete_names_each_remaining_worker(caplog) -> None:
    calls: list[tuple[str, int]] = []
    release = threading.Event()

    def blocked_in_native_wait(self):
        release.wait(timeout=2)
        return {"late": True}

    executor, route = _executor(blocked_in_native_wait, calls, timeout=0.01)
    await executor.execute(ExecutionRequest(route_spec=route, payload={}))
    with caplog.at_level(logging.WARNING):
        await executor.shutdown(timeout=0.02)
    release.set()
    await _wait_for_idle_workers(executor)

    [record] = [
        r
        for r in caplog.records
        if r.getMessage().startswith("stackemic.sync_workers.shutdown_incomplete")
    ]
    assert record.active_sync_workers == 1
    [worker] = record.sync_workers
    assert worker["operation"] == "Thread.run"
    assert worker["detached_reason"] == "deadline"
    assert worker["detached_seconds"] >= 0
    assert "blocked_in_native_wait" in worker["stack"]
    assert "Thread.run" in record.getMessage()
    assert "blocked_in_native_wait" in record.getMessage()


async def _wait_for_idle_workers(executor: RouteExecutor) -> None:
    with anyio.fail_after(10):
        while executor.sync_worker_snapshot()["active"]:
            await anyio.sleep(0.001)


def test_runtime_bindings_expose_adapter_response_preparer() -> None:
    assert "response_preparer" in RuntimeBindings.__dataclass_fields__
    assert "shutdown_timeout_seconds" in RuntimeBindings.__dataclass_fields__
    assert "sync_worker_limit" in RuntimeBindings.__dataclass_fields__
