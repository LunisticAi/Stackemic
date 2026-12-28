"""Supervisor-launched mode of the persistent application runtime service."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from stackemic.runtime.application_service import app_registry
from stackemic.runtime.application_service import paths as runtime_paths
from stackemic.runtime.application_service import service as service_module
from stackemic.runtime.application_service.coordination import (
    StartupCoordinator,
    StartupState,
)
from stackemic.runtime.application_service.service import main as service_main
from stackemic.runtime.application_service.supervision import StartupRequest, write_startup_request

from tools.test_runtime_isolation import use_account_runtime_root

_ATTEMPT = "00000000-0000-4000-8000-0000000000bb"
posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX ownership and modes")


@pytest.fixture
def runtime_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    use_account_runtime_root(monkeypatch, tmp_path / "account")
    monkeypatch.chdir(tmp_path)
    redirected: list[Path] = []
    monkeypatch.setattr(service_module, "_redirect_output_to_log", redirected.append)
    return runtime_paths.runtime_home("shop")


def _fail_resolution(monkeypatch: pytest.MonkeyPatch, observed: dict[str, Any]) -> None:
    def resolve(app_name: str) -> Any:
        observed["app_name"] = app_name
        observed["probe"] = os.environ.get("STACKEMIC_SUPERVISED_PROBE")
        raise RuntimeError("boom")

    monkeypatch.setattr(app_registry, "resolve_app", resolve)


def _startup_error(home: Path) -> dict[str, Any]:
    return json.loads(runtime_paths.startup_error_file(home).read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "argv",
    [
        ["--app", "shop"],
        ["--app", "shop", "--supervised", "--startup-attempt", _ATTEMPT],
        ["--app", "shop", "--startup-attempt", _ATTEMPT, "--environment-file", "/x.env"],
    ],
)
def test_service_requires_exactly_one_start_mode(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        service_main(argv)

    assert caught.value.code == 2


@posix_only
def test_supervised_service_redirects_output_and_uses_requested_attempt(
    monkeypatch: pytest.MonkeyPatch, runtime_home: Path
) -> None:
    redirected: list[Path] = []
    monkeypatch.setattr(service_module, "_redirect_output_to_log", redirected.append)
    observed: dict[str, Any] = {}
    _fail_resolution(monkeypatch, observed)
    write_startup_request(runtime_home, StartupRequest(_ATTEMPT))

    assert service_main(["--app", "shop", "--supervised"]) == 1

    assert redirected == [runtime_paths.service_log_file(runtime_home)]
    assert observed["app_name"] == "shop"
    error = _startup_error(runtime_home)
    assert error["startup_attempt_id"] == _ATTEMPT
    assert error["code"] == "application_runtime_startup_failed"
    assert not runtime_paths.startup_request_file(runtime_home).exists()


@posix_only
def test_supervised_service_owns_and_fails_its_generation_without_a_client(
    monkeypatch: pytest.MonkeyPatch, runtime_home: Path
) -> None:
    _fail_resolution(monkeypatch, {})

    assert service_main(["--app", "shop", "--supervised"]) == 1

    record = StartupCoordinator("shop").read()
    assert record is not None
    assert record.state is StartupState.FAILED
    assert record.owner.pid == os.getpid()
    assert record.failure is not None
    assert record.failure["code"] == "application_runtime_startup_failed"
    assert record.failure["message"] == "boom"


@posix_only
def test_supervised_service_leaves_a_client_owned_generation_to_the_client(
    monkeypatch: pytest.MonkeyPatch, runtime_home: Path
) -> None:
    _fail_resolution(monkeypatch, {})
    client_owned = StartupCoordinator("shop").coordinate(timeout_seconds=1.0).record

    assert service_main(["--app", "shop", "--supervised"]) == 1

    record = StartupCoordinator("shop").read()
    assert record is not None
    assert record.generation == client_owned.generation
    assert record.state is StartupState.STARTING


@posix_only
def test_supervised_service_applies_environment_file_before_loading_app(
    monkeypatch: pytest.MonkeyPatch, runtime_home: Path, tmp_path: Path
) -> None:
    monkeypatch.setenv("STACKEMIC_SUPERVISED_PROBE", "inherited")
    environment = tmp_path / "runtime.env"
    environment.write_text("STACKEMIC_SUPERVISED_PROBE=from-file\n", encoding="utf-8")
    environment.chmod(0o600)
    observed: dict[str, Any] = {}
    _fail_resolution(monkeypatch, observed)

    assert (
        service_main(["--app", "shop", "--supervised", "--environment-file", str(environment)]) == 1
    )

    assert observed["probe"] == "from-file"


@posix_only
def test_supervised_service_rejects_unsafe_environment_file_before_loading_app(
    monkeypatch: pytest.MonkeyPatch, runtime_home: Path, tmp_path: Path
) -> None:
    environment = tmp_path / "runtime.env"
    environment.write_text("STACKEMIC_SUPERVISED_PROBE=from-file\n", encoding="utf-8")
    environment.chmod(0o644)
    observed: dict[str, Any] = {}
    _fail_resolution(monkeypatch, observed)

    assert (
        service_main(["--app", "shop", "--supervised", "--environment-file", str(environment)]) == 1
    )

    assert observed == {}
    assert _startup_error(runtime_home)["code"] == (
        "application_runtime_supervisor_environment_file_invalid"
    )


def _endpoint() -> dict[str, Any]:
    return {
        "runtime_id": "runtime-a",
        "runtime_fingerprint": "fingerprint",
        "artifact_identity": "artifact",
        "pid": os.getpid(),
        "process_started_at": 123.0,
        "url": "http://127.0.0.1:9",
    }


@posix_only
def test_supervised_readiness_is_published_after_the_server_starts(
    runtime_home: Path,
) -> None:
    coordinator = StartupCoordinator("shop")
    generation = coordinator.coordinate(timeout_seconds=1.0).record.generation
    server = SimpleNamespace(started=False, should_exit=False)
    phases: list[str] = []
    publisher = threading.Thread(
        target=service_module._publish_readiness,
        args=(server, phases.append, coordinator, generation, _endpoint()),
        kwargs={"poll_interval": 0.01},
    )

    publisher.start()
    assert coordinator.read().state is StartupState.STARTING
    assert phases == []
    server.started = True
    publisher.join(timeout=5.0)

    assert not publisher.is_alive()
    record = coordinator.read()
    assert record.state is StartupState.READY
    assert record.endpoint == _endpoint()
    assert phases == ["ready"]


def test_unsupervised_readiness_records_the_ready_phase_only() -> None:
    server = SimpleNamespace(started=True, should_exit=False)
    phases: list[str] = []

    service_module._publish_readiness(server, phases.append, None, None, _endpoint())

    assert phases == ["ready"]


@pytest.mark.parametrize("started", [True, False])
def test_the_runtime_registers_once_its_server_listens_and_before_it_is_ready(
    monkeypatch: pytest.MonkeyPatch, started: bool
) -> None:
    events: list[str] = []
    monkeypatch.setattr(
        service_module, "register_installed_runtime", lambda: events.append("registered")
    )
    server = SimpleNamespace(started=started, should_exit=not started)

    service_module._publish_readiness(server, events.append, None, None, _endpoint())

    assert events == (["registered", "ready"] if started else [])


@posix_only
def test_supervised_readiness_is_not_published_when_the_server_exits_first(
    runtime_home: Path,
) -> None:
    coordinator = StartupCoordinator("shop")
    generation = coordinator.coordinate(timeout_seconds=1.0).record.generation
    server = SimpleNamespace(started=False, should_exit=True)
    phases: list[str] = []

    service_module._publish_readiness(
        server, phases.append, coordinator, generation, _endpoint(), poll_interval=0.01
    )

    assert coordinator.read().state is StartupState.STARTING
    assert phases == []


@posix_only
def test_output_redirection_appends_to_a_private_log(tmp_path: Path) -> None:
    log = tmp_path / "service.log"
    log.write_text("previous\n", encoding="utf-8")
    log.chmod(0o644)
    script = (
        "import sys\n"
        "from pathlib import Path\n"
        "from stackemic.runtime.application_service.service import _redirect_output_to_log\n"
        "_redirect_output_to_log(Path(sys.argv[1]))\n"
        "print('stdout-line')\n"
        "print('stderr-line', file=sys.stderr)\n"
    )

    completed = subprocess.run(
        [sys.executable, "-c", script, str(log)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == ""
    assert completed.stderr == ""
    assert log.read_text(encoding="utf-8").splitlines() == [
        "previous",
        "stdout-line",
        "stderr-line",
    ]
    assert log.stat().st_mode & 0o777 == 0o600
