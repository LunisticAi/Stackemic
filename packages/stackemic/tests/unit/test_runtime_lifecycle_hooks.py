"""Application lifecycle hooks: ``Stackemic.on_start`` and ``Stackemic.on_stop``."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Any

import pytest
from stackemic import GET, BaseModel, RuntimeStartEvent, RuntimeStopEvent, Stack, Stackemic
from stackemic import workers as workers_module
from stackemic.runtime.serve.lifecycle import RuntimeLifecycle
from stackemic.tooling.testing import testing_database_for
from starlette.testclient import TestClient


def _api(**options: Any) -> Stackemic:
    class Ping(Stack(BaseModel)):
        __tablename__ = "lifecycle_ping"

        @GET("", auth=False)
        def ping(self) -> dict[str, bool]:
            return {"ok": True}

    return Stackemic(
        "lifecycle.app",
        stacks=[Ping],
        database=testing_database_for([Ping]),
        mode="dev",
        schema_management={"mode": "bootstrap"},
        **options,
    )


def test_direct_lifespan_runs_start_and_stop_hooks_in_order() -> None:
    api = _api()
    events: list[Any] = []

    @api.on_start
    async def first_start(event: RuntimeStartEvent) -> None:
        events.append(("start-async", event))

    @api.on_start
    def second_start(event: RuntimeStartEvent) -> None:
        events.append(("start-sync", event.reason))

    @api.on_stop
    async def first_stop(event: RuntimeStopEvent) -> None:
        events.append(("stop-async", event))

    @api.on_stop
    def second_stop(event: RuntimeStopEvent) -> None:
        events.append(("stop-sync", event.reason))

    assert callable(first_start) and callable(second_stop)
    with TestClient(api.app):
        assert [name for name, _ in events] == ["start-async", "start-sync"]

    start = events[0][1]
    assert start == RuntimeStartEvent(
        reason="direct",
        app_name="lifecycle.app",
        runtime_id=None,
        previous_runtime_id=None,
        previous_exit=None,
    )
    assert [name for name, _ in events[2:]] == ["stop-async", "stop-sync"]
    assert events[2][1] == RuntimeStopEvent(
        reason="shutdown", app_name="lifecycle.app", runtime_id=None
    )
    assert events[3][1] == "shutdown"


def test_start_hooks_run_after_the_application_is_ready_to_serve() -> None:
    api = _api()
    observed: list[str] = []

    @api.on_start
    def check_state(_event: RuntimeStartEvent) -> None:
        observed.append(api.runtime_state.status)

    with TestClient(api.app) as client:
        assert client.get(api.config.routes[0].path).status_code == 200

    assert observed == ["starting"]


@pytest.mark.asyncio
async def test_failing_start_hook_fails_startup_and_skips_stop_hooks() -> None:
    api = _api()
    stopped: list[str] = []

    @api.on_start
    def broken(_event: RuntimeStartEvent) -> None:
        raise RuntimeError("cache warmup failed")

    @api.on_stop
    def stop(_event: RuntimeStopEvent) -> None:
        stopped.append("stop")

    with pytest.raises(RuntimeError, match="cache warmup failed"):
        async with api.app.router.lifespan_context(api.app):
            pass

    assert stopped == []
    assert api.runtime_state.status == "failed"


def test_failing_stop_hook_is_logged_and_does_not_block_later_hooks(
    caplog: pytest.LogCaptureFixture,
) -> None:
    api = _api()
    stopped: list[str] = []

    @api.on_stop
    def broken(_event: RuntimeStopEvent) -> None:
        raise RuntimeError("flush failed")

    @api.on_stop
    def later(_event: RuntimeStopEvent) -> None:
        stopped.append("later")

    with caplog.at_level(logging.ERROR, logger="stackemic.runtime.serve.lifecycle"):
        with TestClient(api.app):
            pass

    assert stopped == ["later"]
    assert "Stop hook" in caplog.text
    assert "flush failed" in caplog.text


def test_stop_hooks_share_the_shutdown_timeout(caplog: pytest.LogCaptureFixture) -> None:
    api = _api(shutdown_timeout_seconds=0.2)
    stopped: list[str] = []
    release = threading.Event()

    @api.on_stop
    async def slow(_event: RuntimeStopEvent) -> None:
        await asyncio.sleep(5)

    @api.on_stop
    def blocked(_event: RuntimeStopEvent) -> None:
        release.wait(5)

    @api.on_stop
    def never(_event: RuntimeStopEvent) -> None:
        stopped.append("never")

    started = time.monotonic()
    with caplog.at_level(logging.ERROR, logger="stackemic.runtime.serve.lifecycle"):
        with TestClient(api.app):
            pass
    release.set()

    assert time.monotonic() - started < 3.0
    assert stopped == []
    assert "timed out" in caplog.text


def test_hooks_must_be_callable() -> None:
    api = _api()

    with pytest.raises(TypeError, match="on_start hook must be callable"):
        api.on_start("not callable")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="on_stop hook must be callable"):
        api.on_stop(None)  # type: ignore[arg-type]


def test_bound_start_event_is_used_once() -> None:
    api = _api()
    reasons: list[tuple[str, str | None]] = []

    @api.on_start
    def record(event: RuntimeStartEvent) -> None:
        reasons.append((event.reason, event.runtime_id))

    api._lifecycle.bind_start(
        RuntimeStartEvent(
            reason="supervisor_autostart",
            app_name="lifecycle.app",
            runtime_id="runtime-a",
            previous_runtime_id="runtime-0",
            previous_exit="clean",
        )
    )
    with TestClient(api.app):
        pass
    with TestClient(api.app):
        pass

    assert reasons == [("supervisor_autostart", "runtime-a"), ("direct", None)]


def test_first_requested_stop_reason_wins_and_resets_per_lifespan() -> None:
    api = _api()
    stops: list[tuple[str, str | None]] = []

    @api.on_stop
    def record(event: RuntimeStopEvent) -> None:
        stops.append((event.reason, event.runtime_id))

    api._lifecycle.bind_start(
        RuntimeStartEvent(
            reason="client",
            app_name="lifecycle.app",
            runtime_id="runtime-a",
            previous_runtime_id=None,
            previous_exit=None,
        )
    )
    with TestClient(api.app):
        api._lifecycle.request_stop("runtime_stop")
        api._lifecycle.request_stop("signal")
    with TestClient(api.app):
        pass

    assert stops == [("runtime_stop", "runtime-a"), ("shutdown", None)]


def test_request_stop_rejects_unknown_reasons() -> None:
    lifecycle = RuntimeLifecycle()

    with pytest.raises(ValueError, match="Unknown runtime stop reason"):
        lifecycle.request_stop("reboot")  # type: ignore[arg-type]


def _child(name: str, table: str) -> Stackemic:
    class Child(Stack(BaseModel)):
        __tablename__ = table

        @GET("", auth=False)
        def child(self) -> dict[str, bool]:
            return {"ok": True}

    return Stackemic(
        name,
        stacks=[Child],
        database=testing_database_for([Child]),
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )


def _root(child: Stackemic, mode: str) -> Stackemic:
    class Root(Stack(BaseModel)):
        __tablename__ = f"lifecycle_root_{mode}"

        @GET("", auth=False)
        def root(self) -> dict[str, bool]:
            return {"ok": True}

    return Stackemic(
        "root.app",
        stacks=[Root],
        database=testing_database_for([Root, *child.config.models]),
        mode="dev",
        schema_management={"mode": "bootstrap"},
        apps=[child],
        apps_modes={child.name: mode},
    )


def test_root_runs_hooks_of_merged_children_with_its_own_events() -> None:
    child = _child("merged-child", "lifecycle_merged_child")
    seen: list[tuple[str, str, str]] = []
    child.on_start(lambda event: seen.append(("child-start", event.reason, event.app_name)))
    child.on_stop(lambda event: seen.append(("child-stop", event.reason, event.app_name)))
    root = _root(child, "merge")
    root.on_start(lambda event: seen.append(("root-start", event.reason, event.app_name)))
    root.on_stop(lambda event: seen.append(("root-stop", event.reason, event.app_name)))

    with TestClient(root.app):
        pass

    assert seen == [
        ("child-start", "direct", "root.app"),
        ("root-start", "direct", "root.app"),
        ("root-stop", "shutdown", "root.app"),
        ("child-stop", "shutdown", "root.app"),
    ]


def test_preserved_children_receive_the_root_start_and_stop_reasons() -> None:
    child = _child("preserved-child", "lifecycle_preserved_child")
    seen: list[tuple[str, str, str, str | None]] = []
    child.on_start(
        lambda event: seen.append(("child-start", event.reason, event.app_name, event.runtime_id))
    )
    child.on_stop(
        lambda event: seen.append(("child-stop", event.reason, event.app_name, event.runtime_id))
    )
    root = _root(child, "preserve")
    root._lifecycle.bind_start(
        RuntimeStartEvent(
            reason="crash_restart",
            app_name="root.app",
            runtime_id="runtime-a",
            previous_runtime_id="runtime-0",
            previous_exit="crash",
        )
    )

    with TestClient(root.app):
        root._lifecycle.request_stop("runtime_stop")

    assert seen == [
        ("child-start", "crash_restart", "preserved-child", "runtime-a"),
        ("child-stop", "runtime_stop", "preserved-child", "runtime-a"),
    ]


def test_cli_worker_process_lifespan_runs_no_hooks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(workers_module, "_worker", None)
    api = _api()
    calls: list[str] = []

    @api.on_start
    def started(event: RuntimeStartEvent) -> None:
        calls.append(f"start:{event.reason}")

    @api.on_stop
    def stopped(event: RuntimeStopEvent) -> None:
        calls.append(f"stop:{event.reason}")

    with TestClient(api.app):
        pass
    assert calls == ["start:direct", "stop:shutdown"]

    calls.clear()
    workers_module._enter_worker(workers_module.WorkerInfo("cli", None, None))
    with TestClient(api.app):
        assert workers_module.current_worker() is not None
    assert calls == []


def test_stop_hook_that_ends_cancelled_is_logged_and_the_shutdown_completes(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A hook may await work that the stop cancelled; the shutdown still completes."""

    api = _api(shutdown_timeout_seconds=2.0)
    stopped: list[str] = []

    @api.on_stop
    async def drain(_event: RuntimeStopEvent) -> None:
        cancelled: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        cancelled.cancel()
        await cancelled

    @api.on_stop
    def later(_event: RuntimeStopEvent) -> None:
        stopped.append("later")

    with caplog.at_level(logging.ERROR, logger="stackemic.runtime.serve.lifecycle"):
        with TestClient(api.app):
            pass

    assert stopped == ["later"]
    assert "was cancelled" in caplog.text
