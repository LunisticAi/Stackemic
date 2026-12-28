"""Start and stop reasons that the persistent runtime gives to application hooks."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from stackemic import RuntimeStartEvent
from stackemic.runtime.application_service import ApplicationRuntimeClient, app_registry
from stackemic.runtime.application_service import paths as runtime_paths
from stackemic.runtime.application_service import service as service_module
from stackemic.runtime.application_service.generation import (
    GenerationRecord,
    read_generation_record,
    write_generation_record,
)
from stackemic.runtime.application_service.service import _start_event

from tools.test_runtime_isolation import use_account_runtime_root

posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX ownership and modes")


def _previous(state: str, stop_reason: str | None = None, **fields: Any) -> GenerationRecord:
    return GenerationRecord(
        runtime_id="runtime-0",
        state=state,  # type: ignore[arg-type]
        pid=4242,
        process_started_at=1700000000.5,
        stop_reason=stop_reason,  # type: ignore[arg-type]
        **fields,
    )


def _payload(**overrides: Any) -> str:
    return json.dumps(_previous("stopped", "runtime_stop").as_payload() | overrides)


@pytest.mark.parametrize(
    ("supervised", "requested", "previous", "reason", "previous_exit"),
    [
        (False, False, None, "client", None),
        (False, False, _previous("stopped", "runtime_stop"), "client", "clean"),
        (False, False, _previous("running"), "client", "crash"),
        (False, False, _previous("stopping", "runtime_stop"), "client", "crash"),
        (False, False, _previous("stopped", "runtime_stop", forced=True), "client", "clean"),
        (False, False, _previous("stopped", "upgrade_handoff"), "upgrade", "clean"),
        (True, False, None, "supervisor_autostart", None),
        (True, False, _previous("stopped", "signal"), "supervisor_autostart", "clean"),
        (True, False, _previous("running"), "crash_restart", "crash"),
        (True, True, _previous("stopped", "runtime_stop"), "supervisor_request", "clean"),
        (True, True, _previous("running"), "supervisor_request", "crash"),
        (True, True, _previous("stopped", "upgrade_handoff"), "upgrade", "clean"),
        (True, False, _previous("stopping", "upgrade_handoff"), "crash_restart", "crash"),
    ],
)
def test_start_event_reason_rules(
    supervised: bool,
    requested: bool,
    previous: GenerationRecord | None,
    reason: str,
    previous_exit: str | None,
) -> None:
    event = _start_event(
        app_name="shop",
        runtime_id="runtime-1",
        supervised=supervised,
        requested=requested,
        previous=previous,
    )

    assert event == RuntimeStartEvent(
        reason=reason,  # type: ignore[arg-type]
        app_name="shop",
        runtime_id="runtime-1",
        previous_runtime_id=None if previous is None else "runtime-0",
        previous_exit=previous_exit,  # type: ignore[arg-type]
    )


@posix_only
def test_generation_record_round_trips_privately(tmp_path: Path) -> None:
    path = runtime_paths.runtime_generation_file(tmp_path)

    running = _previous("running")
    write_generation_record(path, running)
    assert path.stat().st_mode & 0o777 == 0o600
    assert read_generation_record(path) == running

    stopping = _previous("stopping", "runtime_stop")
    write_generation_record(path, stopping)
    assert read_generation_record(path) == stopping

    stopped = _previous("stopped", "signal", cancelled_requests=2, forced=True)
    write_generation_record(path, stopped)
    assert read_generation_record(path) == stopped


@posix_only
@pytest.mark.parametrize(
    "payload",
    [
        "not json",
        _payload(runtime_id=""),
        _payload(state="paused"),
        _payload(stop_reason="reboot"),
        _payload(pid=0),
        _payload(pid=True),
        _payload(process_started_at=-1),
        _payload(cancelled_requests=-1),
        _payload(forced="yes"),
        _payload(source="another-runtime"),
        json.dumps({"runtime_id": "r", "state": "running", "stop_reason": None}),
    ],
)
def test_invalid_generation_record_reads_as_absent(tmp_path: Path, payload: str) -> None:
    path = runtime_paths.runtime_generation_file(tmp_path)
    path.write_text(payload, encoding="utf-8")
    path.chmod(0o600)

    assert read_generation_record(path) is None


def test_missing_generation_record_reads_as_absent(tmp_path: Path) -> None:
    assert read_generation_record(runtime_paths.runtime_generation_file(tmp_path)) is None


@posix_only
def test_failed_startup_leaves_the_previous_generation_record(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path / "account")
    monkeypatch.chdir(tmp_path)
    home = runtime_paths.runtime_home("shop")
    home.mkdir(parents=True, mode=0o700)
    path = runtime_paths.runtime_generation_file(home)
    write_generation_record(path, _previous("running"))

    def fail(_app_name: str) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(app_registry, "resolve_app", fail)

    assert (
        service_module.main(
            ["--app", "shop", "--startup-attempt", "00000000-0000-4000-8000-000000000001"]
        )
        == 1
    )
    assert read_generation_record(path) == _previous("running")


def test_client_stop_sends_runtime_stop_reason(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")
    requests: list[tuple[str, str, Any]] = []
    monkeypatch.setattr(
        client,
        "_request",
        lambda method, path, payload=None, **_kwargs: requests.append((method, path, payload)),
    )

    assert client._conditional_shutdown(
        {"runtime_id": "runtime-1", "runtime_fingerprint": "fingerprint"},
        reason="runtime_stop",
    )
    assert requests == [
        (
            "POST",
            "/_stackemic/runtime/shutdown",
            {
                "runtime_id": "runtime-1",
                "runtime_fingerprint": "fingerprint",
                "reason": "runtime_stop",
            },
        )
    ]


def test_client_rejects_unknown_shutdown_reason(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")

    with pytest.raises(ValueError, match="shutdown reason"):
        client._conditional_shutdown(
            {"runtime_id": "runtime-1", "runtime_fingerprint": "fingerprint"},
            reason="signal",  # type: ignore[arg-type]
        )


@posix_only
def test_service_rejects_an_installed_app_without_lifecycle_hooks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from types import SimpleNamespace

    use_account_runtime_root(monkeypatch, tmp_path / "account")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        app_registry, "resolve_app", lambda _name: SimpleNamespace(name="shop", app=object())
    )

    assert (
        service_module.main(
            ["--app", "shop", "--startup-attempt", "00000000-0000-4000-8000-000000000001"]
        )
        == 1
    )
    error = json.loads(
        runtime_paths.startup_error_file(runtime_paths.runtime_home("shop")).read_text(
            encoding="utf-8"
        )
    )
    assert error["type"] == "TypeError"
    assert "must be a Stackemic application with start/stop hooks" in error["message"]
