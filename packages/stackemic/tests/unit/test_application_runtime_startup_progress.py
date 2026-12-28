from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from stackemic.runtime.application_service import ApplicationRuntimeClient
from stackemic.runtime.application_service import client as runtime_client
from stackemic.runtime.application_service.client import (
    ApplicationRuntimeStartupError,
    RuntimeObservation,
    RuntimeStatus,
)
from stackemic.runtime.application_service.startup_progress import (
    STARTUP_PHASES,
    read_startup_progress,
    record_startup_phase,
)

from tools.test_runtime_isolation import use_account_runtime_root, use_installed_app_identity


@pytest.fixture(autouse=True)
def _installed_apps(monkeypatch: pytest.MonkeyPatch) -> None:
    use_installed_app_identity(monkeypatch)


def _fake_clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    clock = [0.0]
    monkeypatch.setattr(
        runtime_client,
        "time",
        SimpleNamespace(
            monotonic=lambda: clock[0],
            sleep=lambda delay: clock.__setitem__(0, clock[0] + max(delay, 0.1)),
        ),
    )
    return clock


def _starting_runtime(
    client: ApplicationRuntimeClient,
    monkeypatch: pytest.MonkeyPatch,
    *,
    child_exit_code: int,
    phase: str | None,
    owner_pid: int,
) -> list[str]:
    """Simulate the detached handoff: the launcher child exits, the service owns the lock."""

    spawns: list[str] = []
    observations = [RuntimeObservation(RuntimeStatus.ABSENT)]
    client.home.mkdir(mode=0o700, parents=True, exist_ok=True)

    def spawn(attempt: str) -> SimpleNamespace:
        spawns.append(attempt)
        if phase is not None:
            record_startup_phase(
                client.home,
                app_name=client.app_name,
                startup_attempt_id=attempt,
                phase=phase,
            )
        return SimpleNamespace(pid=owner_pid + 1, poll=lambda: child_exit_code)

    def observe(**_kwargs: object) -> RuntimeObservation:
        if observations:
            return observations.pop()
        return RuntimeObservation(
            RuntimeStatus.ACTIVE_UNREACHABLE,
            lock_held=True,
            lock_owner_pid=owner_pid,
            endpoint_state="missing",
            last_error="Unable to read the application runtime service metadata file.",
        )

    monkeypatch.setattr(client, "observe", observe)
    monkeypatch.setattr(client, "_spawn_service", spawn)
    return spawns


def test_slow_runtime_after_clean_handoff_reports_startup_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=1.5)
    _fake_clock(monkeypatch)
    spawns = _starting_runtime(
        client,
        monkeypatch,
        child_exit_code=0,
        phase="app_import_started",
        owner_pid=os.getpid(),
    )

    with pytest.raises(ApplicationRuntimeStartupError) as raised:
        client.ensure_running()

    error = raised.value
    assert error.code == "application_runtime_startup_timeout"
    assert error.evidence["child_exit_code"] == 0
    assert error.evidence["runtime_startup_phase"] == "app_import_started"
    assert error.evidence["runtime_startup_attempt_id"] == spawns[0]
    assert error.evidence["startup_timeout_seconds"] == 1.5
    message = str(error)
    assert "did not become ready within 1.5 s" in message
    assert "may still be starting" in message
    assert "runtime_startup_phase=app_import_started" in message
    assert "STACKEMIC_RUNTIME_STARTUP_TIMEOUT_SECONDS" in message


def test_failed_launcher_child_still_reports_child_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=1.5)
    _fake_clock(monkeypatch)
    _starting_runtime(
        client,
        monkeypatch,
        child_exit_code=3,
        phase="app_import_started",
        owner_pid=os.getpid(),
    )

    with pytest.raises(ApplicationRuntimeStartupError) as raised:
        client.ensure_running()

    assert raised.value.code == "application_runtime_child_exit"
    assert raised.value.evidence["child_exit_code"] == 3
    assert "STACKEMIC_RUNTIME_STARTUP_TIMEOUT_SECONDS" not in str(raised.value)


def test_ready_runtime_that_stops_answering_is_active_unreachable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=1.5)
    _fake_clock(monkeypatch)
    _starting_runtime(
        client,
        monkeypatch,
        child_exit_code=0,
        phase="ready",
        owner_pid=os.getpid(),
    )

    with pytest.raises(ApplicationRuntimeStartupError) as raised:
        client.ensure_running()

    assert raised.value.code == "application_runtime_active_unreachable"
    assert raised.value.evidence["runtime_startup_phase"] == "ready"


def test_progress_of_another_process_is_not_the_lock_owner_progress(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")
    client.home.mkdir(mode=0o700, parents=True)
    record_startup_phase(
        client.home,
        app_name="shop",
        startup_attempt_id="00000000-0000-4000-8000-000000000000",
        phase="app_import_started",
    )

    assert read_startup_progress(client.home, app_name="shop", pid=os.getpid()) is not None
    assert read_startup_progress(client.home, app_name="shop", pid=os.getpid() + 1) is None
    assert read_startup_progress(client.home, app_name="other", pid=os.getpid()) is None


def test_startup_phases_are_recorded_in_order_and_logged(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    for phase in STARTUP_PHASES:
        record_startup_phase(
            home,
            app_name="shop",
            startup_attempt_id="00000000-0000-4000-8000-000000000000",
            phase=phase,
        )

    progress = read_startup_progress(home, app_name="shop", pid=os.getpid())
    logged = [
        line.split("phase=", 1)[1].split()[0]
        for line in capsys.readouterr().err.splitlines()
        if "stackemic runtime startup" in line
    ]

    assert STARTUP_PHASES == (
        "lock_acquired",
        "app_import_started",
        "app_import_finished",
        "lifespan_started",
        "ready",
    )
    assert progress is not None
    assert progress["phase"] == "ready"
    assert progress["startup_attempt_id"] == "00000000-0000-4000-8000-000000000000"
    assert logged == list(STARTUP_PHASES)
    assert (home / "startup-progress.json").stat().st_mode & 0o777 == 0o600


def test_unknown_startup_phase_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="phase"):
        record_startup_phase(
            tmp_path,
            app_name="shop",
            startup_attempt_id="00000000-0000-4000-8000-000000000000",
            phase="warming",
        )


def test_default_startup_timeout_covers_heavy_application_imports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("STACKEMIC_RUNTIME_STARTUP_TIMEOUT_SECONDS", raising=False)

    assert ApplicationRuntimeClient(app_name="shop").startup_timeout_seconds == 120.0


async def test_lifespan_capture_reports_the_lifespan_startup_event_once() -> None:
    from stackemic.runtime.application_service.service import _LifespanFailureCapture

    started: list[str] = []
    messages = iter(
        [{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}],
    )
    sent: list[dict[str, str]] = []

    async def app(scope, receive, send) -> None:
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            else:
                await send({"type": "lifespan.shutdown.complete"})
                return

    async def receive() -> dict[str, str]:
        return next(messages)

    async def send(message: dict[str, str]) -> None:
        sent.append(message)

    capture = _LifespanFailureCapture(app, on_startup=lambda: started.append("lifespan"))
    await capture({"type": "lifespan"}, receive, send)

    assert started == ["lifespan"]
    assert [message["type"] for message in sent] == [
        "lifespan.startup.complete",
        "lifespan.shutdown.complete",
    ]
