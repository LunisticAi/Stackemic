"""Client startup delegation to an installed login/boot supervisor."""

from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path
from typing import Any, Iterator

import pytest
from stackemic.runtime.application_service import (
    ApplicationRuntimeClient,
    ApplicationRuntimeStartupError,
    RuntimeObservation,
    RuntimeStatus,
)
from stackemic.runtime.application_service import client as runtime_client
from stackemic.runtime.application_service import paths as runtime_paths
from stackemic.runtime.application_service.supervision import (
    StartupRequest,
    SupervisorError,
    SupervisorManager,
    SupervisorRegistration,
    SupervisorStart,
    supervisor_label,
    supervisor_unit_path,
    write_supervisor_registration,
)

from tools.test_runtime_isolation import use_account_runtime_root, use_installed_app_identity


@pytest.fixture(autouse=True)
def _installed_apps(monkeypatch: pytest.MonkeyPatch) -> None:
    use_installed_app_identity(monkeypatch)


posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX ownership and modes")


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> ApplicationRuntimeClient:
    use_account_runtime_root(monkeypatch, tmp_path)
    monkeypatch.setattr(
        runtime_client.ApplicationRuntimeClient,
        "_sleep_until_poll",
        staticmethod(lambda _deadline: None),
    )
    runtime = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=10.0)

    def no_detached_spawn(_startup_attempt_id: str) -> Any:
        raise AssertionError("a supervised runtime must not be spawned detached")

    monkeypatch.setattr(runtime, "_spawn_service", no_detached_spawn)
    return runtime


def _register() -> SupervisorRegistration:
    registration = SupervisorRegistration(
        app_name="shop",
        manager=SupervisorManager.SYSTEMD,
        label=supervisor_label("shop", SupervisorManager.SYSTEMD),
        unit_path=supervisor_unit_path("shop", SupervisorManager.SYSTEMD),
        interpreter=Path(sys.executable).absolute(),
        environment_prefix=Path(sys.prefix).resolve(),
        environment_file=None,
        starts_at=SupervisorStart.LOGIN,
    )
    write_supervisor_registration(registration)
    return registration


def _ready(runtime: ApplicationRuntimeClient) -> dict[str, Any]:
    return {
        "status": "ready",
        "app_name": "shop",
        "runtime_id": "runtime-a",
        "runtime_fingerprint": runtime.runtime_fingerprint,
        "artifact_identity": runtime.artifact_identity,
        "pid": os.getpid(),
        "process_started_at": 123.0,
        "url": "http://127.0.0.1:9",
        "schema_attestation": {"verified": True},
    }


def _observations(
    monkeypatch: pytest.MonkeyPatch,
    runtime: ApplicationRuntimeClient,
    sequence: list[RuntimeObservation],
) -> None:
    remaining: Iterator[RuntimeObservation] = iter(sequence)
    last = sequence[-1]
    monkeypatch.setattr(runtime, "observe", lambda **_kwargs: next(remaining, last))


@posix_only
@pytest.mark.parametrize("supervisor_started", [False, True])
def test_owner_requests_supervised_start_instead_of_spawning(
    monkeypatch: pytest.MonkeyPatch, client: ApplicationRuntimeClient, supervisor_started: bool
) -> None:
    # `runtime service install` waits for a start that the supervisor makes by itself.
    client._supervisor_started = supervisor_started
    registration = _register()
    requests: list[tuple[SupervisorRegistration, StartupRequest]] = []
    monkeypatch.setattr(
        runtime_client,
        "request_supervised_start",
        lambda registered, *, request: requests.append((registered, request)),
    )
    ready = _ready(client)
    _observations(
        monkeypatch,
        client,
        [
            RuntimeObservation(RuntimeStatus.ABSENT),
            RuntimeObservation(RuntimeStatus.ACTIVE, readiness=ready),
        ],
    )

    assert client.ensure_running() == ready

    assert len(requests) == 1
    assert requests[0][0] == registration
    request = requests[0][1]
    assert str(uuid.UUID(request.startup_attempt_id)) == request.startup_attempt_id
    assert request.by_client is not supervisor_started


@posix_only
def test_owner_reports_supervisor_start_failure_as_startup_error(
    monkeypatch: pytest.MonkeyPatch, client: ApplicationRuntimeClient
) -> None:
    _register()

    def refuse(_registration: SupervisorRegistration, *, request: StartupRequest) -> None:
        raise SupervisorError(
            "application_runtime_supervisor_start_failed",
            "systemctl start failed with exit code 5: unit masked",
        )

    monkeypatch.setattr(runtime_client, "request_supervised_start", refuse)
    _observations(monkeypatch, client, [RuntimeObservation(RuntimeStatus.ABSENT)])

    with pytest.raises(ApplicationRuntimeStartupError) as caught:
        client.ensure_running()

    assert caught.value.code == "application_runtime_supervisor_start_failed"
    assert "unit masked" in str(caught.value)


@posix_only
def test_owner_waits_for_a_supervisor_started_runtime_that_holds_the_lock(
    monkeypatch: pytest.MonkeyPatch, client: ApplicationRuntimeClient
) -> None:
    _register()
    monkeypatch.setattr(runtime_client, "_ACTIVE_UNREACHABLE_GRACE_SECONDS", 0.0)
    monkeypatch.setattr(
        runtime_client,
        "request_supervised_start",
        lambda *_args, **_kwargs: pytest.fail("a running supervised process needs no start"),
    )
    client.home.mkdir(parents=True, exist_ok=True)
    runtime_paths.service_info_file(client.home).write_text("{}", encoding="utf-8")
    starting = RuntimeObservation(
        RuntimeStatus.ACTIVE_UNREACHABLE,
        lock_held=True,
        lock_owner_pid=os.getpid(),
    )
    ready = _ready(client)
    _observations(
        monkeypatch,
        client,
        [starting, starting, starting, RuntimeObservation(RuntimeStatus.ACTIVE, readiness=ready)],
    )

    assert client.ensure_running() == ready


@posix_only
def test_invalid_registration_fails_startup_with_its_code(
    monkeypatch: pytest.MonkeyPatch, client: ApplicationRuntimeClient
) -> None:
    client.home.mkdir(parents=True, exist_ok=True)
    path = runtime_paths.supervisor_registration_file(client.home)
    path.write_text("{}", encoding="utf-8")
    path.chmod(0o600)
    _observations(monkeypatch, client, [RuntimeObservation(RuntimeStatus.ABSENT)])

    with pytest.raises(ApplicationRuntimeStartupError) as caught:
        client.ensure_running()

    assert caught.value.code == "application_runtime_supervisor_registration_invalid"
