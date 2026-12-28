"""A stop of the installed runtime ends within its limit, even with a request that never returns."""

from __future__ import annotations

import asyncio
import json
import logging
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
import uvicorn
import websockets
from stackemic import BaseModel, Stack, Stackemic
from stackemic.runtime.application_service import shutdown as shutdown_module
from stackemic.runtime.application_service.asgi import ApplicationRuntimeASGI, request_label
from stackemic.runtime.application_service.cli_scheduler import WorkspaceCliScheduler
from stackemic.runtime.application_service.shutdown import RuntimeStop, build_runtime_server
from stackemic.runtime.serve.lifecycle import RuntimeLifecycle
from stackemic.tooling.testing.helpers import testing_database_for
from stackemic.websocket import WEBSOCKET, WebSocketConnection


class Hang(Stack(BaseModel)):
    @WEBSOCKET("hang", auth=False)
    async def hang(self, websocket: WebSocketConnection) -> None:
        await websocket.accept()
        # Never reads the socket, so it never sees its client leave.
        await asyncio.Event().wait()


class _CliRunner:
    async def run(self, request: Any) -> dict[str, Any]:
        raise AssertionError("no CLI request is expected")

    def snapshot(self) -> dict[str, int]:
        return {"processes": 0, "idle": 0, "stopped_total": 0}

    def shutdown(self) -> None:
        return None


def _runtime(target: Any) -> ApplicationRuntimeASGI:
    stackemic = target if hasattr(target, "app") else SimpleNamespace(app=target)

    async def acquire(_host: str, _port: int) -> dict[str, Any]:
        raise AssertionError("no listener is expected")

    async def heartbeat(_lease_id: str) -> dict[str, Any]:
        raise AssertionError("no listener is expected")

    async def release(_lease_id: str) -> bool:
        return False

    return ApplicationRuntimeASGI(
        stackemic=stackemic,
        app_name="bounded-stop",
        runtime_identity={},
        runtime_fingerprint="fixture-fingerprint",
        token="t" * 32,
        base_url="http://127.0.0.1:1",
        request_shutdown=lambda _reason: None,
        acquire_asgi_listener=acquire,
        heartbeat_asgi_listener=heartbeat,
        release_asgi_listener=release,
        asgi_listeners=list,
        draining_asgi_listeners=list,
        cli_scheduler=WorkspaceCliScheduler(),
        cli_runner=_CliRunner(),
    )


class _Server:
    should_exit = False
    force_exit = False


@pytest.fixture
def exits(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[int]]:
    """Record ``os._exit`` calls of the exit deadline instead of ending the test process."""

    codes: list[int] = []
    monkeypatch.setattr(shutdown_module.os, "_exit", codes.append)
    yield codes


def _stop(
    lifecycle: RuntimeLifecycle | None = None,
    *,
    events: list[str] | None = None,
    exit_deadline_seconds: float = 60.0,
) -> RuntimeStop:
    record = events if events is not None else []
    return RuntimeStop(
        lifecycle=lifecycle or RuntimeLifecycle(),
        on_stopping=lambda: record.append("stopping"),
        on_abandon=lambda: record.append("abandon"),
        exit_deadline_seconds=exit_deadline_seconds,
    )


def test_first_stop_request_starts_one_graceful_stop() -> None:
    lifecycle = RuntimeLifecycle()
    events: list[str] = []
    stop = _stop(lifecycle, events=events)
    server = _Server()
    stop.attach(server)

    stop.request("runtime_stop")
    stop.request("upgrade_handoff")

    assert events == ["stopping"]
    assert lifecycle.stop_reason == "runtime_stop"
    assert server.should_exit is True
    assert server.force_exit is False
    assert stop.stopping is True
    assert stop.forced is False


_SECOND_SIGNAL_AT_EACH_LINE = """
import signal
import sys

from stackemic.runtime.application_service import shutdown
from stackemic.runtime.serve import lifecycle as lifecycle_module

FILES = {shutdown.__file__, lifecycle_module.__file__}


class Server:
    should_exit = False
    force_exit = False


def stop_with_a_second_signal_at(line_number):
    lifecycle = lifecycle_module.RuntimeLifecycle()
    stop = shutdown.RuntimeStop(
        lifecycle=lifecycle,
        on_stopping=lambda: (stop.forced, lifecycle.stop_reason),
        on_abandon=lambda: None,
        exit_deadline_seconds=60.0,
    )
    server = Server()
    stop.attach(server)
    signal.signal(signal.SIGTERM, lambda *_args: stop.handle_signal())
    seen = 0
    sent = False

    def trace(frame, event, _argument):
        nonlocal seen, sent
        if frame.f_code.co_filename not in FILES:
            return None
        if event == "line" and not sent:
            seen += 1
            if seen == line_number:
                sent = True
                signal.raise_signal(signal.SIGTERM)
        return trace

    sys.settrace(trace)
    signal.raise_signal(signal.SIGTERM)
    sys.settrace(None)
    assert server.should_exit, line_number
    assert not sent or (stop.forced and server.force_exit), line_number
    assert lifecycle.stop_reason == "signal", line_number
    stop.finish()
    return sent


line_number = 1
while stop_with_a_second_signal_at(line_number):
    line_number += 1
print("lines", line_number - 1)
"""


@pytest.mark.skipif(sys.platform == "win32", reason="Windows sends no SIGTERM to a handler")
def test_a_second_signal_during_the_first_one_forces_the_stop_and_never_blocks() -> None:
    # A handler that waits for a lock of its own thread blocks forever: only a process can end it.
    result = subprocess.run(
        [sys.executable, "-c", _SECOND_SIGNAL_AT_EACH_LINE],
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    assert int(result.stdout.split()[-1]) > 10


def test_second_signal_forces_the_stop_and_keeps_the_first_reason(
    exits: list[int],
) -> None:
    lifecycle = RuntimeLifecycle()
    stop = _stop(lifecycle)
    server = _Server()
    stop.attach(server)
    try:
        stop.request("runtime_stop")
        stop.handle_signal()

        assert server.force_exit is True
        assert stop.forced is True
        assert lifecycle.stop_reason == "runtime_stop"
    finally:
        stop.finish()
    assert exits == []


def test_first_signal_starts_a_stop_with_the_signal_reason() -> None:
    lifecycle = RuntimeLifecycle()
    stop = _stop(lifecycle)
    server = _Server()
    stop.attach(server)

    stop.handle_signal()

    assert lifecycle.stop_reason == "signal"
    assert server.should_exit is True
    assert server.force_exit is False


def test_exit_deadline_abandons_a_generation_that_did_not_finish(exits: list[int]) -> None:
    events: list[str] = []
    stop = _stop(events=events, exit_deadline_seconds=0.05)

    stop.arm_exit_deadline()
    deadline = time.monotonic() + 5
    while not exits and time.monotonic() < deadline:
        time.sleep(0.01)

    assert events == ["abandon"]
    assert exits == [0]


def test_exit_deadline_does_nothing_after_the_generation_finished(exits: list[int]) -> None:
    events: list[str] = []
    stop = _stop(events=events, exit_deadline_seconds=0.05)

    stop.arm_exit_deadline()
    stop.finish()
    time.sleep(0.2)

    assert events == []
    assert exits == []


def test_runtime_server_routes_signals_to_the_stop(exits: list[int]) -> None:
    lifecycle = RuntimeLifecycle()
    stop = _stop(lifecycle)
    server = build_runtime_server(uvicorn.Config(_runtime(lambda *_: None)), stop)
    try:
        server.handle_exit(signal.SIGTERM, None)
        assert lifecycle.stop_reason == "signal"
        assert (server.should_exit, server.force_exit) == (True, False)

        server.handle_exit(signal.SIGTERM, None)
        assert server.force_exit is True
    finally:
        stop.finish()
    assert exits == []


@pytest.mark.parametrize(
    ("scope", "label"),
    [
        (
            {
                "type": "websocket",
                "path": "/hang/7",
                "state": {"route_owner": "Hang", "route_method": "hang"},
            },
            "WEBSOCKET Hang.hang",
        ),
        (
            {
                "type": "http",
                "method": "get",
                "path": "/items/7",
                "state": {"route_owner": "Items", "route_method": "get"},
            },
            "GET Items.get",
        ),
        (
            {"type": "http", "method": "POST", "path": "/_stackemic/runtime/cli/invocations/abc"},
            "POST /_stackemic/runtime/cli",
        ),
        (
            {"type": "http", "method": "GET", "path": "/raw/7", "endpoint": request_label},
            ("GET stackemic.runtime.application_service.asgi.request_label"),
        ),
        ({"type": "http", "method": "GET", "path": "/missing/7"}, "GET with no matched route"),
    ],
)
def test_request_label_names_the_endpoint_never_the_request_path(
    scope: dict[str, Any], label: str
) -> None:
    assert request_label(scope) == label
    assert "7" not in request_label(scope)


@pytest.mark.asyncio
async def test_a_request_cancelled_by_the_stop_is_counted_and_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    entered = asyncio.Event()

    async def application(scope: dict[str, Any], _receive: Any, _send: Any) -> None:
        scope.setdefault("state", {}).update(route_owner="Items", route_method="slow")
        entered.set()
        await asyncio.Event().wait()

    runtime = _runtime(application)
    scope = {"type": "http", "method": "GET", "path": "/items/slow/7"}
    sent: list[dict[str, Any]] = []
    task = asyncio.create_task(runtime(scope, _receive_nothing, _record(sent)))
    await entered.wait()
    runtime.mark_stopping()
    caplog.set_level(logging.WARNING, logger="stackemic.runtime.shutdown")

    task.cancel()
    await task

    assert runtime.cancelled_requests == 1
    assert "Cancelled GET Items.slow" in caplog.text
    assert "/items/slow/7" not in caplog.text
    assert runtime.abandon_open_requests() == 0
    start, body = sent
    assert start["status"] == 503
    assert (b"retry-after", b"1") in start["headers"]
    assert json.loads(body["body"]) == {
        "code": "application_runtime_stopping",
        "error": "The application runtime stopped before this request ended; retry it.",
        "retryable": True,
    }


@pytest.mark.asyncio
async def test_a_started_event_stream_that_the_stop_cancels_ends_cleanly() -> None:
    entered = asyncio.Event()

    async def application(_scope: dict[str, Any], _receive: Any, send: Any) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/event-stream; charset=utf-8")],
            }
        )
        await send({"type": "http.response.body", "body": b"data: 1\n\n", "more_body": True})
        entered.set()
        await asyncio.Event().wait()

    runtime = _runtime(application)
    sent: list[dict[str, Any]] = []
    task = asyncio.create_task(
        runtime({"type": "http", "method": "POST", "path": "/mcp"}, _receive_nothing, _record(sent))
    )
    await entered.wait()
    runtime.mark_stopping()

    task.cancel()
    await task

    assert runtime.cancelled_requests == 1
    assert sent[-1] == {"type": "http.response.body", "body": b"", "more_body": False}


@pytest.mark.asyncio
async def test_a_started_body_that_the_stop_cancels_stays_broken() -> None:
    """A truncated JSON or file body must not look complete: the connection breaks."""

    entered = asyncio.Event()

    async def application(_scope: dict[str, Any], _receive: Any, send: Any) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send({"type": "http.response.body", "body": b"  ", "more_body": True})
        entered.set()
        await asyncio.Event().wait()

    runtime = _runtime(application)
    sent: list[dict[str, Any]] = []
    task = asyncio.create_task(
        runtime({"type": "http", "method": "POST", "path": "/cli"}, _receive_nothing, _record(sent))
    )
    await entered.wait()
    runtime.mark_stopping()

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert runtime.cancelled_requests == 1
    assert sent[-1] == {"type": "http.response.body", "body": b"  ", "more_body": True}


@pytest.mark.asyncio
async def test_a_websocket_that_the_stop_cancels_closes_with_service_restart() -> None:
    entered = asyncio.Event()

    async def application(_scope: dict[str, Any], _receive: Any, send: Any) -> None:
        await send({"type": "websocket.accept"})
        entered.set()
        await asyncio.Event().wait()

    runtime = _runtime(application)
    sent: list[dict[str, Any]] = []
    task = asyncio.create_task(
        runtime({"type": "websocket", "path": "/live"}, _receive_nothing, _record(sent))
    )
    await entered.wait()
    runtime.mark_stopping()

    task.cancel()
    await task

    assert sent[-1] == {"type": "websocket.close", "code": 1012, "reason": "runtime stopping"}


def _record(sent: list[dict[str, Any]]) -> Any:
    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    return send


@pytest.mark.asyncio
async def test_a_request_cancelled_while_serving_is_not_a_stop_cancellation() -> None:
    entered = asyncio.Event()

    async def application(_scope: dict[str, Any], _receive: Any, _send: Any) -> None:
        entered.set()
        await asyncio.Event().wait()

    runtime = _runtime(application)
    task = asyncio.create_task(
        runtime({"type": "http", "method": "GET", "path": "/x"}, _receive_nothing, _send_nothing)
    )
    await entered.wait()

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert runtime.cancelled_requests == 0


@pytest.mark.asyncio
async def test_abandoned_requests_are_counted_and_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    entered = asyncio.Event()

    async def application(scope: dict[str, Any], _receive: Any, _send: Any) -> None:
        scope.setdefault("state", {}).update(route_owner="Hang", route_method="stubborn")
        entered.set()
        await asyncio.Event().wait()

    runtime = _runtime(application)
    task = asyncio.create_task(
        runtime({"type": "websocket", "path": "/hang/stubborn"}, _receive_nothing, _send_nothing)
    )
    await entered.wait()
    caplog.set_level(logging.WARNING, logger="stackemic.runtime.shutdown")

    assert runtime.abandon_open_requests() == 1
    assert runtime.cancelled_requests == 1
    assert "Abandoned WEBSOCKET Hang.stubborn" in caplog.text
    task.cancel()


async def _receive_nothing() -> dict[str, Any]:
    await asyncio.Event().wait()
    raise AssertionError("unreachable")


async def _send_nothing(_message: dict[str, Any]) -> None:
    return None


def test_stop_cancels_a_stuck_websocket_after_the_limit_and_runs_the_lifespan_shutdown(
    caplog: pytest.LogCaptureFixture,
    exits: list[int],
) -> None:
    stop_reasons: list[str] = []
    api = Stackemic(
        "bounded-stop",
        stacks=[Hang],
        database=testing_database_for([Hang]),
        shutdown_timeout_seconds=0.5,
    )
    api.on_stop(lambda event: stop_reasons.append(event.reason))
    runtime = _runtime(api)
    stop = RuntimeStop(
        lifecycle=api._lifecycle,
        on_stopping=runtime.mark_stopping,
        on_abandon=lambda: None,
    )
    config = uvicorn.Config(
        runtime,
        log_level="critical",
        lifespan="on",
        timeout_graceful_shutdown=api.shutdown_timeout_seconds,
    )
    server = build_runtime_server(config, stop)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    serving = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    caplog.set_level(logging.WARNING, logger="stackemic.runtime.shutdown")
    serving.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.02)

        async def open_and_leave() -> None:
            async with websockets.connect(f"ws://127.0.0.1:{port}/hang/hang"):
                await asyncio.sleep(0.1)

        asyncio.run(open_and_leave())
        started = time.monotonic()
        stop.request("runtime_stop")
        serving.join(10)
        elapsed = time.monotonic() - started
    finally:
        stop.finish()

    assert not serving.is_alive()
    assert elapsed < 5
    assert runtime.cancelled_requests == 1
    assert stop_reasons == ["runtime_stop"]
    assert "Cancelled WEBSOCKET Hang.hang" in caplog.text
    assert exits == []


def _hold_service_lock(client: Any) -> Any:
    from stackemic.runtime.application_service import paths as runtime_paths
    from stackemic.runtime.application_service.service_lock import ServiceLock

    owner = ServiceLock(runtime_paths.service_lock_file(client.home))
    assert owner.acquire() is True
    return owner


def _record_this_process(client: Any, state: str) -> None:
    import os

    import psutil
    from stackemic.runtime.application_service import paths as runtime_paths
    from stackemic.runtime.application_service.generation import (
        GenerationRecord,
        write_generation_record,
    )

    write_generation_record(
        runtime_paths.runtime_generation_file(client.home),
        GenerationRecord(
            runtime_id="runtime-a",
            state=state,  # type: ignore[arg-type]
            pid=os.getpid(),
            process_started_at=psutil.Process().create_time(),
            stop_reason="runtime_stop",
        ),
    )


def _unreachable(**_kwargs: Any) -> Any:
    from stackemic.runtime.application_service import ApplicationRuntimeError

    raise ApplicationRuntimeError("connection refused")


def test_a_runtime_that_closed_its_endpoint_to_stop_is_observed_as_stopping(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    from stackemic.runtime.application_service import (
        ApplicationRuntimeClient,
        ApplicationRuntimeError,
        RuntimeStatus,
    )

    from tools.test_runtime_isolation import use_account_runtime_root

    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", request_timeout_seconds=0.1)
    owner = _hold_service_lock(client)
    monkeypatch.setattr(client, "_probe_ready", _unreachable)
    try:
        _record_this_process(client, "stopping")
        observation = client.observe(timeout_seconds=5.0)
        with pytest.raises(ApplicationRuntimeError, match="stopping"):
            client.probe_readiness(timeout_seconds=5.0)

        _record_this_process(client, "running")
        unreachable = client.observe(timeout_seconds=5.0)
    finally:
        owner.release()

    assert observation.status is RuntimeStatus.STOPPING
    assert (observation.runtime_id, observation.pid) == ("runtime-a", os.getpid())
    assert unreachable.status is RuntimeStatus.ACTIVE_UNREACHABLE


def test_a_runtime_that_answers_stopping_is_observed_as_stopping(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from stackemic.runtime.application_service import ApplicationRuntimeClient, RuntimeStatus

    from tools.test_runtime_isolation import use_account_runtime_root

    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", request_timeout_seconds=0.1)
    ready = {
        "status": "stopping",
        "runtime_id": "runtime-a",
        "runtime_fingerprint": client.runtime_fingerprint,
        "artifact_identity": client.artifact_identity,
        "pid": 4242,
        "process_started_at": 1.5,
    }
    monkeypatch.setattr(client, "_probe_ready", lambda **_kwargs: ready)

    observation = client.observe(timeout_seconds=5.0)

    assert observation.status is RuntimeStatus.STOPPING
    assert observation.readiness == ready


def test_force_stop_signals_only_the_observed_process(monkeypatch: pytest.MonkeyPatch) -> None:
    from stackemic.runtime.application_service import (
        ApplicationRuntimeClient,
        ApplicationRuntimeError,
        RuntimeObservation,
        RuntimeStatus,
    )
    from stackemic.runtime.application_service import client as runtime_client

    terminated: list[int] = []

    class _Process:
        def __init__(self, pid: int) -> None:
            self.pid = pid

        def terminate(self) -> None:
            terminated.append(self.pid)

    monkeypatch.setattr(runtime_client.psutil, "Process", _Process)
    client = ApplicationRuntimeClient.for_observation(app_name="shop")
    stopping = RuntimeObservation(
        RuntimeStatus.STOPPING, runtime_id="r", pid=4242, process_started_at=1.5
    )

    monkeypatch.setattr(ApplicationRuntimeClient, "process_matches", staticmethod(lambda *_: False))
    client.force_stop_observed(stopping)
    monkeypatch.setattr(ApplicationRuntimeClient, "process_matches", staticmethod(lambda *_: True))
    client.force_stop_observed(stopping)
    with pytest.raises(ApplicationRuntimeError, match="not stopping"):
        client.force_stop_observed(RuntimeObservation(RuntimeStatus.ACTIVE, pid=4242))

    assert terminated == [4242]


def test_launch_budget_that_ends_on_a_stopping_runtime_names_the_replacement(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from stackemic.runtime.application_service import (
        ApplicationRuntimeClient,
        RuntimeObservation,
        RuntimeStatus,
    )
    from stackemic.runtime.application_service.client import _StartupAttempt

    from tools.test_runtime_isolation import use_account_runtime_root

    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")
    attempt = _StartupAttempt(
        last_observation=RuntimeObservation(RuntimeStatus.STOPPING, lock_held=True)
    )

    code = client._startup_timeout_code(attempt)

    assert code == "application_runtime_replacement_timeout"
    assert "stackemic runtime stop shop" in client._timeout_hint(code)
