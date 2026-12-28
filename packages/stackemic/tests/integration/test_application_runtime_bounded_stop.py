"""A request that never returns cannot make an installed runtime impossible to stop."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import time
from collections.abc import Callable
from pathlib import Path

import psutil
import pytest
from stackemic.runtime.application_service import (
    ApplicationRuntimeClient,
    RuntimeObservation,
    RuntimeStatus,
    stop_application_runtime,
)
from stackemic.runtime.application_service import paths as runtime_paths
from stackemic.runtime.application_service.file_exports import APPLICATION_EXPORT_VALUE
from stackemic.runtime.application_service.generation import read_generation_record
from stackemic.runtime.application_service.shutdown import EXIT_DEADLINE_SECONDS
from stackemic.tooling.cli import main as tooling_main
from websockets.sync.client import connect

posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX signals")

_APP_SOURCE = """
import asyncio
import os
from pathlib import Path

from stackemic import BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.websocket import WEBSOCKET, WebSocketConnection


class Hang(Stack(BaseModel)):
    @WEBSOCKET("hang", auth=False)
    async def hang(self, websocket: WebSocketConnection) -> None:
        await websocket.accept()
        # Never reads the socket, so it never sees its client leave.
        await asyncio.Event().wait()

    @WEBSOCKET("stubborn", auth=False)
    async def stubborn(self, websocket: WebSocketConnection) -> None:
        await websocket.accept()
        while True:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                pass


def create_app():
    api = Stackemic(
        os.environ["STACKEMIC_TEST_APP_NAME"],
        stacks=[Hang],
        database=SQLite(),
        mode="dev",
        shutdown_timeout_seconds=float(os.environ["STACKEMIC_TEST_SHUTDOWN_TIMEOUT"]),
    )
    reason_file = Path(os.environ["STACKEMIC_TEST_STOP_REASON_FILE"])
    api.on_stop(lambda event: reason_file.write_text(event.reason, encoding="utf-8"))
    return api


def __getattr__(name):
    if name != "api":
        raise AttributeError(f"module has no attribute {name!r}")
    global api
    try:
        return api
    except NameError:
        api = create_app()
        return api
"""


@pytest.fixture
def install_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[[float], ApplicationRuntimeClient]:
    """Install the fixture application with a shutdown limit and return its client."""

    def install(shutdown_timeout_seconds: float) -> ApplicationRuntimeClient:
        digest = hashlib.sha256(str(tmp_path).encode("utf-8")).hexdigest()[:12]
        app_name = f"bounded-stop-{digest}"
        source_root = tmp_path / "source"
        source_root.mkdir()
        (source_root / "app.py").write_text(_APP_SOURCE.lstrip(), encoding="utf-8")
        dist_info = tmp_path / "stackemic_bounded_stop_fixture-1.0.dist-info"
        dist_info.mkdir()
        (dist_info / "METADATA").write_text(
            "Metadata-Version: 2.1\nName: stackemic-bounded-stop-fixture\nVersion: 1.0\n",
            encoding="utf-8",
        )
        (dist_info / "entry_points.txt").write_text(
            f"[stackemic.apps]\n{app_name} = {APPLICATION_EXPORT_VALUE}\n",
            encoding="utf-8",
        )
        (dist_info / "direct_url.json").write_text(
            json.dumps({"dir_info": {"editable": True}, "url": source_root.as_uri()}),
            encoding="utf-8",
        )
        monkeypatch.syspath_prepend(str(tmp_path))
        pythonpath = os.environ.get("PYTHONPATH", "")
        monkeypatch.setenv(
            "PYTHONPATH", os.pathsep.join(part for part in (str(tmp_path), pythonpath) if part)
        )
        monkeypatch.setenv("STACKEMIC_TEST_APP_NAME", app_name)
        monkeypatch.setenv("STACKEMIC_TEST_SHUTDOWN_TIMEOUT", str(shutdown_timeout_seconds))
        monkeypatch.setenv("STACKEMIC_TEST_STOP_REASON_FILE", str(tmp_path / "stop-reason.txt"))
        return ApplicationRuntimeClient(app_name=app_name, workspace=tmp_path)

    return install


@pytest.fixture
def runtimes() -> list[ApplicationRuntimeClient]:
    """Clients whose runtimes the test leaves behind; each one ends after the test."""

    clients: list[ApplicationRuntimeClient] = []
    yield clients
    for client in clients:
        _end_runtime(client)


def _end_runtime(client: ApplicationRuntimeClient) -> None:
    try:
        stop_application_runtime(client.app_name, timeout_seconds=30.0, client=client)
    except Exception:
        record = read_generation_record(runtime_paths.runtime_generation_file(client.home))
        if record is not None and client.process_matches(record.pid, record.process_started_at):
            psutil.Process(record.pid).kill()
    shutil.rmtree(client.home, ignore_errors=True)


def _open_and_leave(client: ApplicationRuntimeClient, path: str) -> None:
    """Open a WebSocket through a public listener, as `launch asgi` serves it, then leave."""

    lease = client.acquire_asgi_listener("127.0.0.1", 0, timeout_seconds=10.0)
    url = str(lease["url"]).replace("http://", "ws://", 1)
    with connect(f"{url}{path}", open_timeout=10):
        time.sleep(0.2)


def _service_log(client: ApplicationRuntimeClient) -> str:
    return runtime_paths.service_log_file(client.home).read_text(encoding="utf-8")


def _stop_reason(tmp_path: Path) -> str:
    return (tmp_path / "stop-reason.txt").read_text(encoding="utf-8")


def _wait_until(condition: Callable[[], bool], *, seconds: float) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() >= deadline:
            raise AssertionError(f"condition did not hold within {seconds:g} s")
        time.sleep(0.05)


def _observe_stopping(client: ApplicationRuntimeClient) -> RuntimeObservation:
    observed: list[RuntimeObservation] = []

    def stopping() -> bool:
        observed.append(client.observe(timeout_seconds=2.0))
        return observed[-1].status is RuntimeStatus.STOPPING

    _wait_until(stopping, seconds=10.0)
    assert RuntimeStatus.ACTIVE_UNREACHABLE not in {item.status for item in observed}
    return observed[-1]


@pytest.mark.integration
def test_stop_cancels_a_stuck_websocket_within_the_limit_and_the_next_start_is_immediate(
    tmp_path: Path,
    install_app: Callable[[float], ApplicationRuntimeClient],
    runtimes: list[ApplicationRuntimeClient],
) -> None:
    client = install_app(1.0)
    runtimes.append(client)
    first = client.ensure_running()
    _open_and_leave(client, "/hang/hang")

    started = time.monotonic()
    receipt = stop_application_runtime(client.app_name, timeout_seconds=20.0, client=client)
    stopped_in = time.monotonic() - started

    assert receipt["status"] == "stopped"
    assert receipt["cancelled_requests"] == 1
    assert receipt["forced"] is False
    assert receipt["stop_reason"] == "runtime_stop"
    assert stopped_in < 10
    assert _stop_reason(tmp_path) == "runtime_stop"
    assert "Cancelled WEBSOCKET Hang.hang" in _service_log(client)

    started = time.monotonic()
    second = client.ensure_running()

    assert second["runtime_id"] != first["runtime_id"]
    assert time.monotonic() - started < 30


@pytest.mark.integration
def test_stop_without_a_stuck_request_runs_the_lifespan_shutdown_and_cancels_nothing(
    tmp_path: Path,
    install_app: Callable[[float], ApplicationRuntimeClient],
    runtimes: list[ApplicationRuntimeClient],
) -> None:
    client = install_app(5.0)
    runtimes.append(client)
    client.ensure_running()

    started = time.monotonic()
    receipt = stop_application_runtime(client.app_name, timeout_seconds=20.0, client=client)

    assert time.monotonic() - started < 5
    assert (receipt["cancelled_requests"], receipt["forced"]) == (0, False)
    assert _stop_reason(tmp_path) == "runtime_stop"


@pytest.mark.integration
def test_second_runtime_stop_forces_a_runtime_that_is_still_stopping(
    install_app: Callable[[float], ApplicationRuntimeClient],
    runtimes: list[ApplicationRuntimeClient],
    capsys: pytest.CaptureFixture[str],
) -> None:
    client = install_app(60.0)
    runtimes.append(client)
    client.ensure_running()
    _open_and_leave(client, "/hang/hang")
    capsys.readouterr()

    assert tooling_main(["runtime", "stop", client.app_name, "--timeout", "3"]) == 2
    first = json.loads(capsys.readouterr().out)
    assert first["code"] == "application_runtime_stop_timeout"
    assert first["status"] == "stopping"

    started = time.monotonic()
    assert tooling_main(["runtime", "stop", client.app_name, "--timeout", "20"]) == 0
    second = json.loads(capsys.readouterr().out)

    assert time.monotonic() - started < EXIT_DEADLINE_SECONDS + 5
    assert second["status"] == "stopped"
    assert second["previous_status"] == "stopping"
    assert second["forced"] is True
    assert second["cancelled_requests"] == 1
    assert second["stop_reason"] == "runtime_stop"


@pytest.mark.integration
def test_a_request_that_ignores_cancellation_does_not_keep_the_runtime_alive(
    install_app: Callable[[float], ApplicationRuntimeClient],
    runtimes: list[ApplicationRuntimeClient],
) -> None:
    client = install_app(1.0)
    runtimes.append(client)
    client.ensure_running()
    _open_and_leave(client, "/hang/stubborn")

    receipt = stop_application_runtime(client.app_name, timeout_seconds=30.0, client=client)

    assert receipt["status"] == "stopped"
    assert receipt["cancelled_requests"] == 1
    assert receipt["forced"] is False
    assert "Abandoned WEBSOCKET Hang.stubborn" in _service_log(client)


@posix_only
@pytest.mark.integration
def test_sigterm_reports_the_signal_reason_to_on_stop_hooks(
    tmp_path: Path,
    install_app: Callable[[float], ApplicationRuntimeClient],
    runtimes: list[ApplicationRuntimeClient],
) -> None:
    client = install_app(5.0)
    runtimes.append(client)
    ready = client.ensure_running()
    pid, started_at = int(ready["pid"]), float(ready["process_started_at"])

    os.kill(pid, signal.SIGTERM)
    _wait_until(lambda: not client.process_matches(pid, started_at), seconds=15.0)

    record = read_generation_record(runtime_paths.runtime_generation_file(client.home))
    assert record is not None
    assert (record.state, record.stop_reason, record.forced) == ("stopped", "signal", False)
    assert _stop_reason(tmp_path) == "signal"


@posix_only
@pytest.mark.integration
def test_second_sigterm_ends_a_stuck_shutdown(
    install_app: Callable[[float], ApplicationRuntimeClient],
    runtimes: list[ApplicationRuntimeClient],
) -> None:
    client = install_app(60.0)
    runtimes.append(client)
    ready = client.ensure_running()
    pid, started_at = int(ready["pid"]), float(ready["process_started_at"])
    _open_and_leave(client, "/hang/hang")

    os.kill(pid, signal.SIGTERM)
    stopping = _observe_stopping(client)
    assert (stopping.runtime_id, stopping.pid) == (ready["runtime_id"], pid)

    os.kill(pid, signal.SIGTERM)
    _wait_until(
        lambda: not client.process_matches(pid, started_at),
        seconds=EXIT_DEADLINE_SECONDS + 5,
    )

    record = read_generation_record(runtime_paths.runtime_generation_file(client.home))
    assert record is not None
    assert (record.state, record.stop_reason, record.forced) == ("stopped", "signal", True)
    assert record.cancelled_requests == 1
