from __future__ import annotations

import json
from argparse import Namespace
from contextlib import nullcontext
from pathlib import Path

import pytest
from stackemic.runtime.application_service import RuntimeObservation, RuntimeStatus
from stackemic.tooling.dispatch import dispatch
from stackemic.tooling.parser import build_parser

from tools.test_runtime_isolation import use_account_runtime_root, use_installed_app_identity


@pytest.fixture(autouse=True)
def _installed_apps(monkeypatch: pytest.MonkeyPatch) -> None:
    use_installed_app_identity(monkeypatch)


def _active_observation(*, runtime_id: str = "runtime-a") -> RuntimeObservation:
    ready = {
        "runtime_id": runtime_id,
        "runtime_fingerprint": "running",
        "artifact_identity": "running-artifact",
        "pid": 999_999,
        "process_started_at": 123.0,
    }
    return RuntimeObservation(
        RuntimeStatus.IDENTITY_MISMATCH,
        readiness=ready,
        runtime_id=runtime_id,
        pid=999_999,
        process_started_at=123.0,
        lock_held=True,
        endpoint_available=True,
    )


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, delay: float) -> None:
        self.now += delay


class _RuntimeControlStub:
    @staticmethod
    def assert_stop_allowed(_readiness: dict[str, object]) -> None:
        pass


def _default_location() -> dict[str, object]:
    """The profile and runtime home that every runtime receipt of ``users.api`` names."""
    from stackemic.runtime.application_service import paths

    return {
        "profile": None,
        "runtime_home": str(paths.profile_runtime_home("users.api", None)),
    }


@pytest.mark.parametrize("operation", ["start", "status", "stop"])
def test_runtime_parser_exposes_start_status_and_stop(operation: str) -> None:
    args = build_parser().parse_args(["runtime", operation, "users.api"])

    assert args.command == "runtime"
    assert args.runtime_cmd == operation
    assert args.application == "users.api"


def test_runtime_start_emits_structured_readiness_receipt(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.tooling.commands import runtime as runtime_command

    class StartableRuntime:
        def __init__(self, **_kwargs: object) -> None:
            pass

        @staticmethod
        def ensure_running() -> dict[str, object]:
            return {"status": "ready", "runtime_id": "runtime-a", "pid": 123}

    monkeypatch.setattr(runtime_command, "ApplicationRuntimeClient", StartableRuntime)

    result = runtime_command.handle_runtime(Namespace(application="users.api", runtime_cmd="start"))
    receipt = json.loads(capsys.readouterr().out)

    assert result == 0
    assert receipt == {
        "application": "users.api",
        "format_version": 1,
        "operation": "runtime.start",
        "outcome": "started",
        "pid": 123,
        "runtime_id": "runtime-a",
        "status": "ready",
        **_default_location(),
    }


def test_dispatch_routes_runtime_control_to_handler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.tooling.commands import runtime as runtime_command

    called: list[Namespace] = []
    monkeypatch.setattr(
        runtime_command,
        "handle_runtime",
        lambda args: called.append(args) or 7,
    )
    args = Namespace(
        command="runtime",
        runtime_cmd="status",
        application="users.api",
    )

    assert dispatch(args) == 7
    assert called == [args]


def test_runtime_status_serializes_endpoint_metadata_error(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.runtime.application_service.endpoint import RuntimeEndpointError
    from stackemic.tooling.commands import runtime as runtime_command

    class InvalidEndpointRuntime:
        request_timeout_seconds = 1.0

        def __init__(self, **_kwargs: object) -> None:
            pass

        @staticmethod
        def observe(*, timeout_seconds: float) -> RuntimeObservation:
            assert timeout_seconds == 1.0
            raise RuntimeEndpointError(
                "application_runtime_endpoint_metadata_invalid",
                "endpoint metadata is malformed",
                endpoint_state="malformed",
            )

    monkeypatch.setattr(runtime_command, "ApplicationRuntimeClient", InvalidEndpointRuntime)

    result = runtime_command.handle_runtime(
        Namespace(application="users.api", runtime_cmd="status")
    )
    receipt = json.loads(capsys.readouterr().out)

    assert result == 2
    assert receipt["code"] == "application_runtime_endpoint_metadata_invalid"
    assert receipt["evidence"] == {
        "endpoint_available": False,
        "endpoint_state": "malformed",
    }


def test_runtime_status_reports_listeners_loop_and_ownership(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.tooling.commands import runtime as runtime_command

    use_account_runtime_root(monkeypatch, tmp_path)
    serving = {"port": 8011, "state": "serving", "leases": 1, "open_connections": 2}
    draining = {"port": 8011, "state": "draining", "leases": 0, "open_connections": 1}
    loop = {"stalls": 3, "max_lag_seconds": 28.0}
    report = {"application": "users.api", "notices": []}
    pools = {"heavy": {"processes": 2, "running": 1, "idle": 1, "queued": 0}}

    class ObservedRuntime:
        app_name = "users.api"
        request_timeout_seconds = 1.0

        def __init__(self, **_kwargs: object) -> None:
            pass

        @staticmethod
        def observe(*, timeout_seconds: float) -> RuntimeObservation:
            observation = _active_observation()
            assert observation.readiness is not None
            observation.readiness.update(
                {
                    "asgi_listeners": [serving],
                    "asgi_listeners_draining": [draining],
                    "event_loop": loop,
                    "startup_report": report,
                    "worker_pools": pools,
                }
            )
            return observation

    monkeypatch.setattr(runtime_command, "ApplicationRuntimeClient", ObservedRuntime)

    result = runtime_command.handle_runtime(
        Namespace(application="users.api", runtime_cmd="status")
    )
    receipt = json.loads(capsys.readouterr().out)

    assert result == 0
    assert receipt["asgi_listeners"] == [serving]
    assert receipt["asgi_listeners_draining"] == [draining]
    assert receipt["event_loop"] == loop
    assert receipt["startup_report"] == report
    assert receipt["worker_pools"] == pools
    assert receipt["ownership"] == {
        "locks": {
            "service": {"present": False},
            "lifecycle": {"present": False},
            "startup": {"present": False},
        },
        "startup_record": None,
    }


def test_runtime_stack_emits_task_and_thread_stacks(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.tooling.commands import runtime as runtime_command

    args = build_parser().parse_args(["runtime", "stack", "users.api", "--timeout", "2.5"])
    dump = {
        "pid": 42,
        "captured_at": 1.0,
        "tasks": [{"name": "Task-1", "stack": ["listeners.py:68 in acquire"]}],
        "threads": [{"name": "MainThread", "stack": ["service.py:1 in main"]}],
    }
    timeouts: list[float] = []

    class DumpingRuntime:
        def __init__(self, **_kwargs: object) -> None:
            pass

        @staticmethod
        def stack_dump(*, timeout_seconds: float) -> dict[str, object]:
            timeouts.append(timeout_seconds)
            return dump

    monkeypatch.setattr(runtime_command, "ApplicationRuntimeClient", DumpingRuntime)

    assert runtime_command.handle_runtime(args) == 0
    receipt = json.loads(capsys.readouterr().out)

    assert timeouts == [2.5]
    assert receipt == {
        "application": "users.api",
        "format_version": 1,
        "operation": "runtime.stack",
        "outcome": "observed",
        "pid": 42,
        "captured_at": 1.0,
        "tasks": dump["tasks"],
        "threads": dump["threads"],
        **_default_location(),
    }


def test_runtime_stop_is_idempotent_and_emits_structured_receipt(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.runtime.application_service import control as runtime_control
    from stackemic.tooling.commands import runtime as runtime_command

    # Receipt semantics must not depend on lifecycle-lock filesystem latency.
    monkeypatch.setattr(runtime_control, "time", _Clock())
    home = tmp_path / "runtime"
    home.mkdir()

    class StoppedRuntime:
        def __init__(self, **_kwargs: object) -> None:
            self.home = home

        def observe(self, *, timeout_seconds: float) -> RuntimeObservation:
            assert timeout_seconds > 0
            return RuntimeObservation(RuntimeStatus.ABSENT)

    monkeypatch.setattr(
        runtime_command,
        "ApplicationRuntimeClient",
        StoppedRuntime,
    )

    result = runtime_command.handle_runtime(
        Namespace(
            application="users.api",
            runtime_cmd="stop",
            timeout=0.1,
        )
    )
    receipt = json.loads(capsys.readouterr().out)

    assert result == 0, receipt
    assert receipt == {
        "application": "users.api",
        "changed": False,
        "format_version": 1,
        "operation": "runtime.stop",
        "other_profiles": [],
        "outcome": "absent",
        "status": "stopped",
        **_default_location(),
    }


def test_runtime_stop_reports_live_unreachable_lock_owner(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.runtime.application_service import control as runtime_control
    from stackemic.tooling.commands import runtime as runtime_command

    class UnreachableRuntime:
        def __init__(self, **_kwargs: object) -> None:
            self.home = tmp_path

        def observe(self, *, timeout_seconds: float) -> RuntimeObservation:
            assert timeout_seconds <= 0.2
            return RuntimeObservation(
                RuntimeStatus.ACTIVE_UNREACHABLE,
                lock_held=True,
                lock_owner_pid=4321,
                endpoint_available=False,
                last_error="connection refused",
            )

    monkeypatch.setattr(runtime_command, "ApplicationRuntimeClient", UnreachableRuntime)
    # The 0.2 s budget covers the observation only; a synced lifecycle lock file
    # under machine load must not consume it.
    monkeypatch.setattr(
        runtime_control,
        "runtime_lifecycle_lock",
        lambda _app_name, *, timeout_seconds: nullcontext(),
    )

    result = runtime_command.handle_runtime(
        Namespace(application="users.api", runtime_cmd="stop", timeout=0.2)
    )
    receipt = json.loads(capsys.readouterr().out)

    assert result == 2
    assert receipt["code"] == "application_runtime_active_unreachable"
    assert receipt["status"] == "active_unreachable"
    assert receipt["evidence"]["lock_owner_pid"] == 4321


def test_runtime_stop_requires_runtime_exit_endpoint_closure_and_lock_release(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.runtime.application_service import (
        ApplicationRuntimeControlError,
        stop_application_runtime,
    )
    from stackemic.runtime.application_service import control as runtime_control

    unreachable = RuntimeObservation(
        RuntimeStatus.ACTIVE_UNREACHABLE,
        lock_held=True,
        lock_owner_pid=999_999,
        endpoint_available=False,
    )
    observations = [_active_observation()]

    class Runtime(_RuntimeControlStub):
        home = tmp_path

        def observe(self, *, timeout_seconds: float) -> RuntimeObservation:
            del timeout_seconds
            return observations.pop(0) if observations else unreachable

        def shutdown_observed(self, _observation: RuntimeObservation, *, deadline: float) -> None:
            del deadline

        @staticmethod
        def process_matches(_pid: int, _process_started_at: float) -> bool:
            return True

    clock = _Clock()
    monkeypatch.setattr(runtime_control, "time", clock)

    with pytest.raises(ApplicationRuntimeControlError) as exc_info:
        stop_application_runtime("users.api", client=Runtime(), timeout_seconds=0.1)

    assert exc_info.value.code == "application_runtime_stop_timeout"
    assert "active_unreachable" in str(exc_info.value)
    assert exc_info.value.status == "active_unreachable"
    assert exc_info.value.evidence == {
        "endpoint_available": False,
        "endpoint_error": None,
        "endpoint_state": "missing",
        "last_probe_error": None,
        "lock_held": True,
        "lock_owner_pid": 999_999,
        "pid": None,
        "process_started_at": None,
        "runtime_id": None,
    }


def test_runtime_stop_rejects_unexpected_generation_before_shutdown(tmp_path: Path) -> None:
    from stackemic.runtime.application_service import (
        ApplicationRuntimeControlError,
        stop_application_runtime,
    )

    class Runtime(_RuntimeControlStub):
        home = tmp_path

        def observe(self, *, timeout_seconds: float) -> RuntimeObservation:
            assert timeout_seconds > 0
            return _active_observation(runtime_id="runtime-b")

        def shutdown_observed(self, *_args: object, **_kwargs: object) -> None:
            pytest.fail("unexpected runtime generation must not receive shutdown")

    with pytest.raises(ApplicationRuntimeControlError) as exc_info:
        stop_application_runtime(
            "users.api",
            timeout_seconds=10.0,
            client=Runtime(),
            expected_runtime_id="runtime-a",
        )

    assert exc_info.value.code == "application_runtime_generation_mismatch"
    assert exc_info.value.evidence["runtime_id"] == "runtime-b"


def test_runtime_stop_preserves_last_state_when_deadline_expires_before_final_sleep(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.runtime.application_service import (
        ApplicationRuntimeControlError,
        stop_application_runtime,
    )
    from stackemic.runtime.application_service import control as runtime_control

    observations = iter(
        (
            _active_observation(),
            RuntimeObservation(
                RuntimeStatus.ACTIVE_UNREACHABLE,
                lock_held=True,
                lock_owner_pid=4321,
                endpoint_available=False,
                last_error="connection refused",
            ),
        )
    )

    class Runtime(_RuntimeControlStub):
        home = tmp_path

        def observe(self, *, timeout_seconds: float) -> RuntimeObservation:
            assert timeout_seconds > 0
            return next(observations)

        def shutdown_observed(self, _observation: RuntimeObservation, *, deadline: float) -> None:
            del deadline

        @staticmethod
        def process_matches(_pid: int, _process_started_at: float) -> bool:
            return True

    ticks = iter((0.0, 0.0, 0.0, 0.0, 0.0, 0.09, 0.1))

    class DeadlineClock:
        @staticmethod
        def monotonic() -> float:
            return next(ticks)

        @staticmethod
        def sleep(_delay: float) -> None:
            pytest.fail("deadline expiry must occur before sleep")

    monkeypatch.setattr(runtime_control, "time", DeadlineClock)

    with pytest.raises(ApplicationRuntimeControlError) as exc_info:
        stop_application_runtime("users.api", client=Runtime(), timeout_seconds=0.1)

    assert exc_info.value.code == "application_runtime_stop_timeout"
    assert exc_info.value.status == "active_unreachable"
    assert exc_info.value.evidence["lock_owner_pid"] == 4321
    assert exc_info.value.evidence["last_probe_error"] == "connection refused"


def test_runtime_stop_normalizes_deadline_expiry_during_shutdown_request(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.runtime.application_service import (
        ApplicationRuntimeControlError,
        ApplicationRuntimeError,
        stop_application_runtime,
    )
    from stackemic.runtime.application_service import control as runtime_control

    clock = _Clock()

    class Runtime(_RuntimeControlStub):
        home = tmp_path

        def observe(self, *, timeout_seconds: float) -> RuntimeObservation:
            assert timeout_seconds > 0
            return _active_observation()

        def shutdown_observed(self, _observation: RuntimeObservation, *, deadline: float) -> None:
            clock.now = deadline
            raise ApplicationRuntimeError("Application runtime operation reached its deadline.")

    monkeypatch.setattr(runtime_control, "time", clock)

    with pytest.raises(ApplicationRuntimeControlError) as exc_info:
        stop_application_runtime("users.api", client=Runtime(), timeout_seconds=0.1)

    assert exc_info.value.code == "application_runtime_stop_timeout"
    assert exc_info.value.status == "identity_mismatch"
    assert exc_info.value.evidence["pid"] == 999_999
    assert exc_info.value.evidence["runtime_id"] == "runtime-a"


@pytest.mark.parametrize(
    ("lock_held", "endpoint_available"),
    ((True, False), (False, True)),
)
def test_runtime_stop_does_not_succeed_until_endpoint_closes_and_lock_releases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lock_held: bool,
    endpoint_available: bool,
) -> None:
    from stackemic.runtime.application_service import (
        ApplicationRuntimeControlError,
        stop_application_runtime,
    )
    from stackemic.runtime.application_service import control as runtime_control

    final = RuntimeObservation(
        RuntimeStatus.ACTIVE_UNREACHABLE,
        lock_held=lock_held,
        lock_owner_pid=4321 if lock_held else None,
        endpoint_available=endpoint_available,
        last_error="endpoint did not close" if endpoint_available else None,
    )
    observations = [_active_observation()]

    class Runtime(_RuntimeControlStub):
        home = tmp_path

        def observe(self, *, timeout_seconds: float) -> RuntimeObservation:
            assert timeout_seconds > 0
            return observations.pop(0) if observations else final

        def shutdown_observed(self, _observation: RuntimeObservation, *, deadline: float) -> None:
            del deadline

        @staticmethod
        def process_matches(_pid: int, _process_started_at: float) -> bool:
            return False

    clock = _Clock()
    monkeypatch.setattr(runtime_control, "time", clock)

    with pytest.raises(ApplicationRuntimeControlError) as exc_info:
        stop_application_runtime("users.api", client=Runtime(), timeout_seconds=0.1)

    assert exc_info.value.code == "application_runtime_stop_timeout"
    assert exc_info.value.evidence["endpoint_available"] is endpoint_available
    assert exc_info.value.evidence["lock_held"] is lock_held


def test_runtime_stop_accepts_identity_mismatch_but_never_routes_workload(tmp_path: Path) -> None:
    from stackemic.runtime.application_service import stop_application_runtime

    observations = iter(
        (
            _active_observation(),
            RuntimeObservation(RuntimeStatus.ABSENT),
        )
    )
    shutdowns: list[str] = []

    class Runtime(_RuntimeControlStub):
        home = tmp_path

        def observe(self, *, timeout_seconds: float) -> RuntimeObservation:
            assert timeout_seconds > 0
            return next(observations)

        def shutdown_observed(self, observation: RuntimeObservation, *, deadline: float) -> None:
            assert deadline > 0
            shutdowns.append(str(observation.runtime_id))

        @staticmethod
        def process_matches(_pid: int, _process_started_at: float) -> bool:
            return False

    receipt = stop_application_runtime("users.api", client=Runtime(), timeout_seconds=10.0)

    assert shutdowns == ["runtime-a"]
    assert receipt["status"] == "stopped"
    assert receipt["previous_status"] == "identity_mismatch"


def test_runtime_stop_never_controls_a_newer_generation(tmp_path: Path) -> None:
    from stackemic.runtime.application_service import (
        ApplicationRuntimeError,
        stop_application_runtime,
    )

    shutdowns: list[str] = []

    class Runtime(_RuntimeControlStub):
        home = tmp_path

        def observe(self, *, timeout_seconds: float) -> RuntimeObservation:
            assert timeout_seconds > 0
            return _active_observation(runtime_id="runtime-newer")

        @staticmethod
        def assert_stop_allowed(_readiness: dict[str, object]) -> None:
            raise ApplicationRuntimeError("newer generation cannot be downgraded")

        def shutdown_observed(self, observation: RuntimeObservation, *, deadline: float) -> None:
            del deadline
            shutdowns.append(str(observation.runtime_id))

    with pytest.raises(ApplicationRuntimeError, match="newer generation"):
        stop_application_runtime("users.api", client=Runtime(), timeout_seconds=1.0)

    assert shutdowns == []


def _stopping_observation(*, runtime_id: str = "runtime-a") -> RuntimeObservation:
    return RuntimeObservation(
        RuntimeStatus.STOPPING,
        runtime_id=runtime_id,
        pid=999_999,
        process_started_at=123.0,
        lock_held=True,
        lock_owner_pid=999_999,
        endpoint_state="valid_closed",
    )


def _write_stopped_record(home: Path, **fields: object) -> None:
    from stackemic.runtime.application_service import paths as runtime_paths
    from stackemic.runtime.application_service.generation import (
        GenerationRecord,
        write_generation_record,
    )

    write_generation_record(
        runtime_paths.runtime_generation_file(home),
        GenerationRecord(
            runtime_id="runtime-a",
            state="stopped",
            pid=999_999,
            process_started_at=123.0,
            **fields,  # type: ignore[arg-type]
        ),
    )


def test_runtime_stop_forces_a_generation_that_is_already_stopping(tmp_path: Path) -> None:
    from stackemic.runtime.application_service import stop_application_runtime

    forced: list[str | None] = []
    observations = [_stopping_observation()]

    class Runtime(_RuntimeControlStub):
        home = tmp_path

        def observe(self, *, timeout_seconds: float) -> RuntimeObservation:
            del timeout_seconds
            return observations.pop(0) if observations else RuntimeObservation(RuntimeStatus.ABSENT)

        def shutdown_observed(self, *_args: object, **_kwargs: object) -> None:
            pytest.fail("a stopping runtime has no endpoint to ask for a second graceful stop")

        def force_stop_observed(self, observation: RuntimeObservation) -> None:
            forced.append(observation.runtime_id)
            _write_stopped_record(
                tmp_path, stop_reason="runtime_stop", cancelled_requests=1, forced=True
            )

        @staticmethod
        def process_matches(_pid: int, _process_started_at: float) -> bool:
            return False

    receipt = stop_application_runtime("users.api", client=Runtime(), timeout_seconds=5.0)

    assert forced == ["runtime-a"]
    assert receipt["outcome"] == "stopped"
    assert receipt["previous_status"] == "stopping"
    assert receipt["forced"] is True
    assert receipt["cancelled_requests"] == 1
    assert receipt["stop_reason"] == "runtime_stop"


def test_runtime_stop_reports_requests_the_graceful_stop_cancelled(tmp_path: Path) -> None:
    from stackemic.runtime.application_service import stop_application_runtime

    observations = [_active_observation(), _stopping_observation()]

    class Runtime(_RuntimeControlStub):
        home = tmp_path

        def observe(self, *, timeout_seconds: float) -> RuntimeObservation:
            del timeout_seconds
            if observations:
                return observations.pop(0)
            _write_stopped_record(tmp_path, stop_reason="runtime_stop", cancelled_requests=2)
            return RuntimeObservation(RuntimeStatus.ABSENT)

        def shutdown_observed(self, _observation: RuntimeObservation, *, deadline: float) -> None:
            del deadline

        @staticmethod
        def process_matches(_pid: int, _process_started_at: float) -> bool:
            return False

    receipt = stop_application_runtime("users.api", client=Runtime(), timeout_seconds=5.0)

    assert (receipt["cancelled_requests"], receipt["forced"]) == (2, False)


def test_runtime_stop_that_times_out_while_stopping_says_how_to_force_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.runtime.application_service import (
        ApplicationRuntimeControlError,
        stop_application_runtime,
    )
    from stackemic.runtime.application_service import control as runtime_control

    observations = [_active_observation()]

    class Runtime(_RuntimeControlStub):
        home = tmp_path

        def observe(self, *, timeout_seconds: float) -> RuntimeObservation:
            del timeout_seconds
            return observations.pop(0) if observations else _stopping_observation()

        def shutdown_observed(self, _observation: RuntimeObservation, *, deadline: float) -> None:
            del deadline

        @staticmethod
        def process_matches(_pid: int, _process_started_at: float) -> bool:
            return True

    monkeypatch.setattr(runtime_control, "time", _Clock())

    with pytest.raises(ApplicationRuntimeControlError) as exc_info:
        stop_application_runtime("users.api", client=Runtime(), timeout_seconds=0.1)

    assert exc_info.value.code == "application_runtime_stop_timeout"
    assert exc_info.value.status == "stopping"
    assert "Run the stop again to force it." in str(exc_info.value)


def test_runtime_status_names_the_process_of_a_stopping_runtime(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.tooling.commands import runtime as runtime_command

    class StoppingRuntime:
        request_timeout_seconds = 1.0
        app_name = "users.api"

        def __init__(self, **_kwargs: object) -> None:
            pass

        @staticmethod
        def observe(*, timeout_seconds: float) -> RuntimeObservation:
            del timeout_seconds
            return _stopping_observation()

    monkeypatch.setattr(runtime_command, "ApplicationRuntimeClient", StoppingRuntime)
    monkeypatch.setattr(runtime_command, "runtime_ownership_snapshot", lambda _app: {})

    result = runtime_command.handle_runtime(
        Namespace(application="users.api", runtime_cmd="status")
    )
    receipt = json.loads(capsys.readouterr().out)

    assert result == 0
    assert receipt["status"] == "stopping"
    assert (receipt["runtime_id"], receipt["pid"]) == ("runtime-a", 999_999)


@pytest.mark.parametrize(
    "arguments",
    [("status",), ("stop", "--timeout", "5")],
    ids=lambda arguments: arguments[0],
)
def test_installed_runtime_command_inside_a_checkout_acts_on_the_default_profile(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    arguments: tuple[str, ...],
) -> None:
    """An installed app's runtime command acts on its own runtime from any folder.

    The folder is a source checkout whose environment installs the app in editable
    mode, so a handoff to ``uv run --project`` would select its development profile.
    """
    import sys

    from stackemic.runtime.application_service import paths
    from stackemic.tooling import cli, project

    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "pyproject.toml").write_text(
        '[project]\nname = "users-api"\nversion = "0.1.0"\ndependencies = ["stackemic"]\n',
        encoding="utf-8",
    )
    dev_home = paths.profile_runtime_home("users.api", "dev-checkout-0123456789")
    dev_home.mkdir(mode=0o700, parents=True)
    dev_lock = paths.lifecycle_lock_file(dev_home)
    dev_lock.write_bytes(b"1")
    touched = dev_lock.stat().st_mtime_ns
    monkeypatch.chdir(checkout)
    monkeypatch.setattr(
        sys, "argv", ["stackemic", "runtime", *arguments[:1], "users.api", *arguments[1:]]
    )
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "installed-app"))
    monkeypatch.delenv(project.HANDOFF_ENV, raising=False)
    monkeypatch.delenv(paths.RUNTIME_PROFILE_ENVIRONMENT_KEY, raising=False)
    monkeypatch.setattr(project.shutil, "which", lambda name: "/usr/bin/uv")
    monkeypatch.setattr(project, "installs_application", lambda: True)
    monkeypatch.setattr(project, "_execute", lambda argv, env: pytest.fail(f"handed off: {argv}"))

    assert cli.main() == 0

    receipt = json.loads(capsys.readouterr().out)
    assert receipt["status"] in {"absent", "stopped"}
    assert receipt["profile"] is None
    assert receipt["runtime_home"] == str(paths.profile_runtime_home("users.api", None))
    assert receipt["other_profiles"] == []
    assert dev_lock.stat().st_mtime_ns == touched
    assert [path.name for path in dev_home.iterdir()] == [dev_lock.name]


def test_runtime_stop_names_another_profile_that_runs_the_app(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.databases.file_lock import exclusive_file_lock
    from stackemic.runtime.application_service import paths

    monkeypatch.setenv(paths.RUNTIME_PROFILE_ENVIRONMENT_KEY, "placeholder")
    installed_home = paths.profile_runtime_home("users.api", None)
    installed_home.mkdir(mode=0o700, parents=True)

    with exclusive_file_lock(
        paths.service_lock_file(installed_home), payload=b"3583775", timeout=0
    ):
        assert (
            dispatch(
                build_parser().parse_args(
                    ["runtime", "stop", "users.api", "--profile", "dev-checkout-0123456789"]
                )
            )
            == 0
        )

    receipt = json.loads(capsys.readouterr().out)
    assert receipt["outcome"] == "absent"
    assert receipt["profile"] == "dev-checkout-0123456789"
    assert receipt["runtime_home"] == str(
        paths.profile_runtime_home("users.api", "dev-checkout-0123456789")
    )
    assert receipt["other_profiles"] == [
        {
            "database": None,
            "pid": 3583775,
            "profile": None,
            "runtime_home": str(installed_home),
            "same_database": None,
        }
    ]


def test_runtime_status_flags_another_profile_on_the_same_database(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import ExitStack

    from stackemic.databases.file_lock import exclusive_file_lock
    from stackemic.runtime.application_service import paths

    monkeypatch.delenv(paths.RUNTIME_PROFILE_ENVIRONMENT_KEY, raising=False)
    homes = {
        None: paths.profile_runtime_home("users.api", None),
        "alice": paths.profile_runtime_home("users.api", "alice"),
        "bob": paths.profile_runtime_home("users.api", "bob"),
    }
    databases = {None: "/data/users.db", "alice": "/data/users.db", "bob": "/data/bob.db"}
    with ExitStack() as held:
        for profile, home in homes.items():
            home.mkdir(mode=0o700, parents=True)
            record = paths.runtime_database_file(home)
            record.write_text(
                json.dumps({"pid": 4242, "database": databases[profile]}), encoding="utf-8"
            )
            record.chmod(0o600)
            held.enter_context(
                exclusive_file_lock(paths.service_lock_file(home), payload=b"4242", timeout=0)
            )
        assert dispatch(build_parser().parse_args(["runtime", "status", "users.api"])) == 0

    receipt = json.loads(capsys.readouterr().out)
    assert receipt["database"] == "/data/users.db"
    assert [
        (entry["profile"], entry["database"], entry["same_database"])
        for entry in receipt["other_profiles"]
    ] == [("alice", "/data/users.db", True), ("bob", "/data/bob.db", False)]
