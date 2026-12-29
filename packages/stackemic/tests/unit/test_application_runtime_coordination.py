from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from stackemic.databases.file_lock import ExclusiveFileLockError, exclusive_file_lock
from stackemic.runtime.application_service import coordination
from stackemic.runtime.application_service import paths as runtime_paths
from stackemic.runtime.application_service.client import (
    ApplicationRuntimeClient,
    ApplicationRuntimeStartupError,
    RuntimeObservation,
    RuntimeStatus,
)
from stackemic.runtime.application_service.coordination import (
    StartupCoordinationError,
    StartupCoordinator,
    StartupDecision,
    StartupFailureScope,
    StartupOwnerIdentity,
    StartupRecord,
    StartupRole,
    StartupState,
    runtime_lifecycle_lock,
    runtime_ownership_snapshot,
)

from tools.test_runtime_isolation import use_account_runtime_root, use_installed_app_identity


@pytest.fixture(autouse=True)
def _installed_apps(monkeypatch: pytest.MonkeyPatch) -> None:
    use_installed_app_identity(monkeypatch)


def test_runtime_lifecycle_lock_serializes_mutations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    home = runtime_paths.runtime_home("shop")

    with runtime_lifecycle_lock("shop", timeout_seconds=10.0):
        assert runtime_paths.lifecycle_lock_file(home).read_text(encoding="ascii") == str(
            os.getpid()
        )
        with pytest.raises(ExclusiveFileLockError) as raised:
            with exclusive_file_lock(
                runtime_paths.lifecycle_lock_file(home),
                payload=b"other",
                timeout=0.0,
            ):
                pass

    assert raised.value.reason == "locked"


def test_runtime_lifecycle_lock_reports_owner_on_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)

    with runtime_lifecycle_lock("shop", timeout_seconds=10.0):
        with pytest.raises(RuntimeError, match=f"owner_pid={os.getpid()}"):
            with runtime_lifecycle_lock("shop", timeout_seconds=0.0):
                pass


def test_startup_coordinator_atomically_elects_one_generation_owner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    barrier = threading.Barrier(3)
    decisions = []

    def coordinate_start() -> None:
        barrier.wait(timeout=5)
        decisions.append(StartupCoordinator("shop").coordinate())

    threads = [threading.Thread(target=coordinate_start) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert all(not thread.is_alive() for thread in threads)
    assert [decision.role for decision in decisions].count(StartupRole.OWNER) == 1
    assert [decision.role for decision in decisions].count(StartupRole.WAITER) == 2
    assert {decision.record.generation for decision in decisions} == {
        decisions[0].record.generation
    }
    record = decisions[0].record
    assert record.runtime_key == "shop"
    assert record.state is StartupState.STARTING
    assert record.owner.pid == os.getpid()
    assert record.owner.process_started_at > 0
    assert record.created_at > 0


def test_startup_coordinator_publishes_ready_without_credentials(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    coordinator = StartupCoordinator("shop")
    decision = coordinator.coordinate()

    record = coordinator.publish_ready(
        decision.record.generation,
        {
            "runtime_id": "runtime-1",
            "runtime_fingerprint": "fingerprint-1",
            "artifact_identity": "artifact-1",
            "pid": 4242,
            "process_started_at": 12.5,
            "url": "http://127.0.0.1:4242",
            "token": "secret-must-not-be-persisted",
        },
    )

    assert record.state is StartupState.READY
    assert record.endpoint == {
        "runtime_id": "runtime-1",
        "runtime_fingerprint": "fingerprint-1",
        "artifact_identity": "artifact-1",
        "pid": 4242,
        "process_started_at": 12.5,
        "url": "http://127.0.0.1:4242",
    }
    assert "secret-must-not-be-persisted" not in runtime_paths.startup_state_file(
        coordinator.home
    ).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("runtime_id", ""),
        ("runtime_fingerprint", ""),
        ("artifact_identity", ""),
        ("pid", -1),
        ("process_started_at", float("nan")),
        ("process_started_at", -1.0),
        ("url", ""),
    ],
)
def test_startup_coordinator_rejects_invalid_ready_endpoint_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    value: object,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    coordinator = StartupCoordinator("shop")
    decision = coordinator.coordinate()
    readiness = {
        "runtime_id": "runtime-1",
        "runtime_fingerprint": "fingerprint-1",
        "artifact_identity": "artifact-1",
        "pid": 4242,
        "process_started_at": 12.5,
        "url": "http://127.0.0.1:4242",
    }
    readiness[field] = value

    with pytest.raises(RuntimeError, match="endpoint identity is incomplete"):
        coordinator.publish_ready(decision.record.generation, readiness)

    assert coordinator.read().state is StartupState.STARTING


def test_startup_waiter_receives_terminal_failure_and_later_call_recovers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    owner = StartupCoordinator("shop")
    starting = owner.coordinate().record
    owner.publish_failed(
        starting.generation,
        code="factory_failed",
        message="factory exploded",
        cause={"type": "RuntimeError"},
        scope=StartupFailureScope.RUNTIME,
    )

    waiter = StartupCoordinator("shop").coordinate(observed_generation=starting.generation)
    assert waiter.role is StartupRole.FAILED
    assert waiter.record.failure == {
        "code": "factory_failed",
        "message": "factory exploded",
        "cause": {"type": "RuntimeError"},
        "scope": "runtime",
    }
    assert waiter.record.failure_scope is StartupFailureScope.RUNTIME

    replacement = StartupCoordinator("shop").coordinate()
    assert replacement.role is StartupRole.OWNER
    assert replacement.record.state is StartupState.STARTING
    assert replacement.record.generation != starting.generation
    assert replacement.record.recovered_from_generation == starting.generation


def test_startup_coordinator_recovers_pid_reuse_by_process_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    first = StartupCoordinator("shop").coordinate().record
    stale_payload = first.to_dict()
    stale_payload["owner"]["process_started_at"] += 100.0
    runtime_paths.startup_state_file(runtime_paths.runtime_home("shop")).write_text(
        json.dumps(stale_payload),
        encoding="utf-8",
    )

    replacement_coordinator = StartupCoordinator("shop")
    replacement = replacement_coordinator.coordinate(observed_generation=first.generation)
    waiter = StartupCoordinator("shop").coordinate(observed_generation=first.generation)

    assert replacement.role is StartupRole.OWNER
    assert replacement.record.generation != first.generation
    assert replacement.record.recovered_from_generation == first.generation
    assert waiter.role is StartupRole.WAITER
    assert waiter.record.generation == replacement.record.generation


def test_unverifiable_owner_identity_does_not_trigger_recovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    first = StartupCoordinator("shop").coordinate().record
    monkeypatch.setattr(
        coordination,
        "psutil",
        SimpleNamespace(
            AccessDenied=coordination.psutil.AccessDenied,
            NoSuchProcess=coordination.psutil.NoSuchProcess,
            ZombieProcess=coordination.psutil.ZombieProcess,
            Process=lambda _pid: (_ for _ in ()).throw(coordination.psutil.AccessDenied()),
        ),
    )

    contender = StartupCoordinator.__new__(StartupCoordinator)
    contender.runtime_key = "shop"
    contender.home = runtime_paths.runtime_home("shop")
    contender.owner = coordination.StartupOwnerIdentity(
        id="00000000-0000-4000-8000-000000000002",
        pid=os.getpid(),
        process_started_at=first.owner.process_started_at,
    )
    decision = contender.coordinate(observed_generation=first.generation)

    assert decision.role is StartupRole.WAITER
    assert decision.record.generation == first.generation


def test_only_matching_generation_owner_can_publish_terminal_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    coordinator = StartupCoordinator("shop")
    starting = coordinator.coordinate().record

    with pytest.raises(RuntimeError, match="generation changed"):
        coordinator.publish_failed(
            "00000000-0000-0000-0000-000000000000",
            code="failed",
            message="wrong generation",
            scope=StartupFailureScope.RUNTIME,
        )

    assert coordinator.read().generation == starting.generation
    assert coordinator.read().state is StartupState.STARTING


def test_coordination_lock_failure_has_actionable_startup_diagnostics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=3.0)
    client.home.mkdir(mode=0o700, parents=True)
    owner = coordination.current_process_identity()

    with exclusive_file_lock(
        runtime_paths.startup_coordination_lock_file(client.home),
        payload=json.dumps(owner.to_dict()).encode("utf-8"),
        timeout=0.0,
    ):
        with pytest.raises(ApplicationRuntimeStartupError) as raised:
            client.ensure_running()

    assert raised.value.code == "application_runtime_coordination_timeout"
    assert raised.value.evidence["runtime_key"] == "shop"
    assert raised.value.evidence["coordination_owner"]["pid"] == os.getpid()
    assert raised.value.evidence["coordination_state"] == "absent"
    assert raised.value.evidence["waited_seconds"] >= 0.1
    assert raised.value.evidence["terminal_startup_cause"] is not None
    assert raised.value.evidence["service_log"].endswith("service.log")


def _healthy_readiness(client: ApplicationRuntimeClient) -> dict[str, object]:
    return {
        "status": "ready",
        "app_name": client.app_name,
        "runtime_id": "runtime-1",
        "runtime_fingerprint": client.runtime_fingerprint,
        "artifact_identity": client.artifact_identity,
        "schema_attestation": {"verified": True},
        "pid": os.getpid(),
        "process_started_at": 123.0,
        "url": "http://127.0.0.1:4321",
    }


def _coordinate_clients_at_barrier(
    clients: list[ApplicationRuntimeClient],
) -> tuple[list[dict[str, object]], list[BaseException]]:
    barrier = threading.Barrier(len(clients))
    results: list[dict[str, object]] = []
    failures: list[BaseException] = []

    def start(client: ApplicationRuntimeClient) -> None:
        try:
            barrier.wait(timeout=5)
            results.append(client.ensure_running())
        except BaseException as exc:
            failures.append(exc)

    threads = [threading.Thread(target=start, args=(client,)) for client in clients]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert all(not thread.is_alive() for thread in threads)
    return results, failures


def test_concurrent_clients_share_one_cold_start_generation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    clients = [
        ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=5) for _ in range(3)
    ]
    owner_started = threading.Event()
    release_owner = threading.Event()
    waiters_ready = threading.Event()
    waiters: set[str] = set()
    waiters_lock = threading.Lock()
    starts: list[str] = []
    ready = _healthy_readiness(clients[0])
    original_coordinate = StartupCoordinator.coordinate

    def coordinate_start(self: StartupCoordinator, **kwargs):
        decision = original_coordinate(self, **kwargs)
        if decision.role is StartupRole.WAITER:
            with waiters_lock:
                waiters.add(self.owner.id)  # one caller polls more than once
                if len(waiters) >= 2:
                    waiters_ready.set()
        return decision

    def observe(client: ApplicationRuntimeClient, **_kwargs) -> RuntimeObservation:
        record = StartupCoordinator(client.app_name).read()
        if record is not None and record.state is StartupState.READY:
            return RuntimeObservation(RuntimeStatus.ACTIVE, readiness=ready)
        return RuntimeObservation(RuntimeStatus.ABSENT)

    def start_owner(client: ApplicationRuntimeClient, **_kwargs) -> dict[str, object]:
        starts.append(client.app_name)
        owner_started.set()
        assert waiters_ready.wait(timeout=5)
        assert release_owner.wait(timeout=5)
        return ready

    monkeypatch.setattr(StartupCoordinator, "coordinate", coordinate_start)
    monkeypatch.setattr(ApplicationRuntimeClient, "observe", observe)
    monkeypatch.setattr(ApplicationRuntimeClient, "_ensure_running_as_owner", start_owner)

    release_thread = threading.Thread(
        target=lambda: (
            owner_started.wait(timeout=5),
            waiters_ready.wait(timeout=5),
            release_owner.set(),
        )
    )
    release_thread.start()
    results, failures = _coordinate_clients_at_barrier(clients)
    release_thread.join(timeout=5)

    assert failures == []
    assert starts == ["shop"]
    assert len(results) == 3
    assert {result["runtime_id"] for result in results} == {"runtime-1"}


def test_concurrent_waiters_receive_owner_terminal_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    clients = [
        ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=5) for _ in range(3)
    ]
    waiters_ready = threading.Event()
    waiters: set[str] = set()
    waiters_lock = threading.Lock()
    original_coordinate = StartupCoordinator.coordinate

    def coordinate_start(self: StartupCoordinator, **kwargs):
        decision = original_coordinate(self, **kwargs)
        if decision.role is StartupRole.WAITER:
            with waiters_lock:
                waiters.add(self.owner.id)  # one caller polls more than once
                if len(waiters) >= 2:
                    waiters_ready.set()
        return decision

    def fail_owner(_client: ApplicationRuntimeClient, **_kwargs):
        assert waiters_ready.wait(timeout=5)
        raise ApplicationRuntimeStartupError(
            "factory_failed",
            "factory exploded",
            evidence={"child_exit_code": 17},
        )

    monkeypatch.setattr(StartupCoordinator, "coordinate", coordinate_start)
    monkeypatch.setattr(
        ApplicationRuntimeClient,
        "observe",
        lambda *_args, **_kwargs: RuntimeObservation(RuntimeStatus.ABSENT),
    )
    monkeypatch.setattr(ApplicationRuntimeClient, "_ensure_running_as_owner", fail_owner)

    results, failures = _coordinate_clients_at_barrier(clients)

    assert results == []
    assert len(failures) == 3
    assert all(isinstance(error, ApplicationRuntimeStartupError) for error in failures)
    assert {getattr(error, "code", None) for error in failures} == {"factory_failed"}
    assert {
        getattr(error, "evidence", {}).get("coordination_generation") for error in failures
    } == {getattr(failures[0], "evidence", {})["coordination_generation"]}
    for error in failures:
        evidence = getattr(error, "evidence", {})
        assert evidence["runtime_key"] == "shop"
        assert evidence["coordination_generation"]
        assert evidence["coordination_state"] == "failed"
        assert evidence["coordination_owner"]["pid"] == os.getpid()
        assert evidence["waited_seconds"] >= 0
        assert evidence["terminal_startup_cause"]["message"] == "factory exploded"
        assert evidence["service_log"].endswith("service.log")
        assert evidence["child_exit_code"] == 17


def test_waiter_rejects_stale_ready_endpoint_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=5)
    owner = StartupCoordinator("shop")
    starting = owner.coordinate().record
    stale_ready = _healthy_readiness(client)
    stale_ready["runtime_id"] = "stale-runtime"
    ready_record = owner.publish_ready(starting.generation, stale_ready)
    live_ready = _healthy_readiness(client)
    live_ready["runtime_id"] = "live-runtime"
    observations = iter(
        [
            RuntimeObservation(RuntimeStatus.ABSENT),
            RuntimeObservation(RuntimeStatus.ACTIVE, readiness=live_ready),
            RuntimeObservation(RuntimeStatus.ACTIVE, readiness=live_ready),
        ]
    )
    probes = 0

    def observe(**_kwargs) -> RuntimeObservation:
        nonlocal probes
        probes += 1
        return next(observations)

    monkeypatch.setattr(client, "observe", observe)
    monkeypatch.setattr(
        StartupCoordinator,
        "coordinate",
        lambda *_args, **_kwargs: StartupDecision(StartupRole.READY, ready_record),
    )

    assert client.ensure_running()["runtime_id"] == "live-runtime"
    assert probes == 3


def test_owner_startup_failure_survives_failure_publication_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=5)
    monkeypatch.setattr(
        client,
        "observe",
        lambda **_kwargs: RuntimeObservation(RuntimeStatus.ABSENT),
    )
    monkeypatch.setattr(
        client,
        "_ensure_running_as_owner",
        lambda **_kwargs: (_ for _ in ()).throw(
            ApplicationRuntimeStartupError(
                "factory_failed",
                "factory exploded",
                evidence={"child_exit_code": 17},
            )
        ),
    )
    monkeypatch.setattr(
        StartupCoordinator,
        "publish_failed",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            StartupCoordinationError("startup lock unavailable")
        ),
    )

    with pytest.raises(ApplicationRuntimeStartupError) as raised:
        client.ensure_running()

    assert raised.value.code == "factory_failed"
    assert raised.value.evidence["owner_startup_failure"]["message"] == "factory exploded"
    assert raised.value.evidence["failure_publication_error"] == "startup lock unavailable"


def test_later_client_recovers_after_runtime_dies_during_startup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=5)
    ready = _healthy_readiness(client)
    attempts = 0

    def start_owner(_client: ApplicationRuntimeClient, **_kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ApplicationRuntimeStartupError(
                "application_runtime_child_exit",
                "runtime exited before readiness",
                evidence={"child_exit_code": 9},
            )
        return ready

    def observe(client: ApplicationRuntimeClient, **_kwargs) -> RuntimeObservation:
        record = StartupCoordinator(client.app_name).read()
        if record is not None and record.state is StartupState.READY:
            return RuntimeObservation(RuntimeStatus.ACTIVE, readiness=ready)
        return RuntimeObservation(RuntimeStatus.ABSENT)

    monkeypatch.setattr(ApplicationRuntimeClient, "observe", observe)
    monkeypatch.setattr(ApplicationRuntimeClient, "_ensure_running_as_owner", start_owner)

    with pytest.raises(ApplicationRuntimeStartupError) as first:
        client.ensure_running()
    recovered = ApplicationRuntimeClient(
        app_name="shop", startup_timeout_seconds=5
    ).ensure_running()

    assert first.value.code == "application_runtime_child_exit"
    assert first.value.evidence["child_exit_code"] == 9
    assert recovered["runtime_id"] == "runtime-1"
    assert attempts == 2


def _dead_owner() -> StartupOwnerIdentity:
    exited = subprocess.Popen([sys.executable, "-c", "pass"])
    exited.wait()
    return StartupOwnerIdentity(id=str(uuid.uuid4()), pid=exited.pid, process_started_at=1.0)


def _leave_crashed_launcher_state(
    owner: StartupOwnerIdentity,
    state: StartupState,
) -> StartupRecord:
    """Write what a launcher that died mid-startup leaves behind."""

    home = runtime_paths.runtime_home("shop")
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    for path, payload in (
        (runtime_paths.startup_coordination_lock_file(home), json.dumps(owner.to_dict())),
        (runtime_paths.lifecycle_lock_file(home), str(owner.pid)),
    ):
        with exclusive_file_lock(path, payload=payload.encode("ascii"), timeout=1):
            pass
    record = StartupRecord(
        runtime_key="shop",
        generation=str(uuid.uuid4()),
        owner=owner,
        created_at=1.0,
        updated_at=1.0,
        state=state,
        failure=(
            {"code": "application_runtime_replacement_timeout", "message": "timed out", "cause": {}}
            if state is StartupState.FAILED
            else None
        ),
    )
    coordination._atomic_write_json(runtime_paths.startup_state_file(home), record.to_dict())
    return record


@pytest.mark.parametrize("state", [StartupState.STARTING, StartupState.FAILED])
def test_launcher_takes_over_startup_ownership_left_by_a_dead_launcher(
    state: StartupState,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    stale = _leave_crashed_launcher_state(_dead_owner(), state)
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=5)
    ready = _healthy_readiness(client)

    def observe(client: ApplicationRuntimeClient, **_kwargs) -> RuntimeObservation:
        record = StartupCoordinator(client.app_name).read()
        if record is not None and record.state is StartupState.READY:
            return RuntimeObservation(RuntimeStatus.ACTIVE, readiness=ready)
        return RuntimeObservation(RuntimeStatus.ABSENT)

    monkeypatch.setattr(ApplicationRuntimeClient, "observe", observe)
    monkeypatch.setattr(
        ApplicationRuntimeClient,
        "_ensure_running_as_owner",
        lambda _client, **_kwargs: ready,
    )

    assert client.ensure_running()["runtime_id"] == "runtime-1"

    record = StartupCoordinator("shop").read()
    assert record is not None
    assert record.state is StartupState.READY
    assert record.owner.pid == os.getpid()
    assert record.recovered_from_generation == stale.generation


def test_reusing_a_healthy_runtime_replaces_a_dead_launchers_failed_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    stale = _leave_crashed_launcher_state(_dead_owner(), StartupState.FAILED)
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=5)
    ready = _healthy_readiness(client)
    monkeypatch.setattr(
        ApplicationRuntimeClient,
        "observe",
        lambda _client, **_kwargs: RuntimeObservation(RuntimeStatus.ACTIVE, readiness=ready),
    )

    assert client.ensure_running() == ready
    record = StartupCoordinator("shop").read()
    assert record is not None
    assert record.state is StartupState.READY
    assert record.owner.pid == os.getpid()
    assert record.endpoint is not None and record.endpoint["runtime_id"] == "runtime-1"
    assert record.recovered_from_generation == stale.generation

    adopted = record
    assert client.ensure_running() == ready
    assert StartupCoordinator("shop").read() == adopted


def test_reusing_a_healthy_runtime_keeps_a_live_owners_starting_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    live_owner = coordination.current_process_identity()
    starting = _leave_crashed_launcher_state(live_owner, StartupState.STARTING)
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=5)
    ready = _healthy_readiness(client)
    monkeypatch.setattr(
        ApplicationRuntimeClient,
        "observe",
        lambda _client, **_kwargs: RuntimeObservation(RuntimeStatus.ACTIVE, readiness=ready),
    )

    assert client.ensure_running() == ready
    assert StartupCoordinator("shop").read() == starting


def test_ownership_snapshot_reports_lock_holders_and_owner_liveness(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    dead = _dead_owner()
    _leave_crashed_launcher_state(dead, StartupState.FAILED)

    released = runtime_ownership_snapshot("shop")
    with runtime_lifecycle_lock("shop", timeout_seconds=10.0):
        held = runtime_ownership_snapshot("shop")

    assert released["locks"]["service"] == {"present": False}
    assert released["locks"]["lifecycle"] == {
        "present": True,
        "held": False,
        "last_owner_pid": dead.pid,
        "last_owner_alive": False,
    }
    assert released["locks"]["startup"] == {
        "present": True,
        "held": False,
        "last_owner_pid": dead.pid,
        "last_owner_alive": False,
    }
    assert released["startup_record"]["state"] == "failed"
    assert released["startup_record"]["owner_pid"] == dead.pid
    assert released["startup_record"]["owner_alive"] is False
    assert released["startup_record"]["failure_code"] == "application_runtime_replacement_timeout"
    assert held["locks"]["lifecycle"] == {
        "present": True,
        "held": True,
        "last_owner_pid": os.getpid(),
        "last_owner_alive": True,
    }
