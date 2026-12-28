from __future__ import annotations

import os
import shlex
import shutil
import time as real_time
from pathlib import Path
from types import SimpleNamespace

import pytest
from stackemic.adapters.asgi import launcher
from stackemic.adapters.asgi.launcher import (
    _monitor_listener,
    main,
    resolve_and_serve,
    run_asgi,
)
from stackemic.runtime.application_service import (
    ApplicationRuntimeAddressInUse,
    ApplicationRuntimeBusy,
    ApplicationRuntimeDisabled,
    ApplicationRuntimeError,
    ApplicationRuntimeStaleClient,
    ApplicationRuntimeStartupError,
    ApplicationRuntimeUnreachable,
)
from stackemic.runtime.application_service.disabled import DisabledRuntime


def test_resolve_and_serve_binds_inside_os_user_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[object] = []

    class _Runtime:
        startup_timeout_seconds = 30.0

        def __init__(self, *, app_name: str) -> None:
            calls.append(("client", app_name))

        def ensure_running(self) -> dict[str, object]:
            calls.append("ensure")
            return {"runtime_id": "one", "runtime_fingerprint": "fingerprint"}

        def startup_progress(self) -> dict[str, object]:
            return {}

        def acquire_asgi_listener(
            self,
            host: str,
            port: int,
            *,
            timeout_seconds: float,
        ) -> dict[str, object]:
            calls.append(("listener", host, port, timeout_seconds))
            return {
                "host": host,
                "port": port,
                "lease_id": "lease",
                "lease_timeout_seconds": 10,
            }

    monkeypatch.setattr(launcher, "ApplicationRuntimeClient", _Runtime)
    monkeypatch.setattr(
        launcher,
        "_monitor_listener",
        lambda runtime, *, host, port, ready, lease: calls.append(
            ("monitor", runtime, host, port, ready, lease)
        ),
    )

    resolve_and_serve("myapp", host="0.0.0.0", port=8080)

    assert calls[:3] == [
        ("client", "myapp"),
        "ensure",
        ("listener", "0.0.0.0", 8080, 30.0),
    ]
    assert calls[3][0] == "monitor"
    assert calls[3][2:4] == ("0.0.0.0", 8080)
    assert calls[3][4]["runtime_id"] == "one"
    assert calls[3][5]["lease_id"] == "lease"


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _fake_runtime(
    calls: list[object],
    *,
    heartbeats: list[object],
    probes: list[object] | None = None,
    fingerprint: str = "fingerprint",
) -> SimpleNamespace:
    probe_results = iter(probes or [])
    heartbeat_results = iter(heartbeats)

    def probe_readiness(*, timeout_seconds: float) -> object:
        calls.append(("probe", timeout_seconds))
        result = next(probe_results)
        if isinstance(result, Exception):
            raise result
        return result

    def heartbeat(lease_id: str, *, timeout_seconds: float) -> object:
        calls.append(("heartbeat", lease_id, timeout_seconds))
        result = next(heartbeat_results)
        if isinstance(result, Exception):
            raise result
        return {"lease_id": lease_id, "lease_timeout_seconds": 9}

    def acquire(host: str, port: int, *, timeout_seconds: float) -> dict[str, object]:
        calls.append(("acquire", host, port, timeout_seconds))
        return {"host": host, "port": port, "lease_id": "new-lease", "lease_timeout_seconds": 9}

    return SimpleNamespace(
        runtime_fingerprint=fingerprint,
        probe_readiness=probe_readiness,
        ensure_running=lambda: calls.append("ensure"),
        acquire_asgi_listener=acquire,
        heartbeat_asgi_listener=heartbeat,
        release_asgi_listener=lambda lease_id, *, timeout_seconds: calls.append(
            ("release", lease_id)
        ),
    )


def _run_monitor(
    monkeypatch: pytest.MonkeyPatch,
    runtime: SimpleNamespace,
    *,
    ticks: int,
    runtime_id: str = "old",
) -> _Clock:
    clock = _Clock()
    monkeypatch.setattr(launcher, "time", clock)
    remaining = iter([False] * ticks + [True])
    _monitor_listener(
        runtime,
        host="127.0.0.1",
        port=9000,
        ready={"runtime_id": runtime_id, "runtime_fingerprint": "fingerprint"},
        lease={"lease_id": "old-lease", "lease_timeout_seconds": 9},
        should_stop=lambda: next(remaining),
    )
    return clock


def test_monitor_heartbeats_with_a_third_of_the_lease_as_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[object] = []
    runtime = _fake_runtime(calls, heartbeats=[None, None])

    _run_monitor(monkeypatch, runtime, ticks=2)

    assert calls == [
        ("heartbeat", "old-lease", 3.0),
        ("heartbeat", "old-lease", 3.0),
        ("release", "old-lease"),
    ]


def test_monitor_keeps_the_lease_while_the_runtime_is_busy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[object] = []
    busy = ApplicationRuntimeUnreachable("Application runtime request failed: timed out")
    runtime = _fake_runtime(
        calls,
        heartbeats=[busy, busy, None],
        probes=[ApplicationRuntimeError("active but unreachable"), busy],
    )

    _run_monitor(monkeypatch, runtime, ticks=3)

    assert [call[0] for call in calls if isinstance(call, tuple)] == [
        "heartbeat",
        "probe",
        "heartbeat",
        "probe",
        "heartbeat",
        "release",
    ]
    assert calls[-1] == ("release", "old-lease")


def test_monitor_reacquires_the_socket_when_the_lease_is_gone_after_a_stall(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[object] = []
    same_runtime = {"status": "ready", "runtime_id": "old", "runtime_fingerprint": "fingerprint"}
    runtime = _fake_runtime(
        calls,
        heartbeats=[ApplicationRuntimeError("ASGI listener lease does not exist"), None],
        probes=[same_runtime],
    )

    _run_monitor(monkeypatch, runtime, ticks=2)

    assert calls == [
        ("heartbeat", "old-lease", 3.0),
        ("probe", 3.0),
        ("acquire", "127.0.0.1", 9000, 9.0),
        ("heartbeat", "new-lease", 3.0),
        ("release", "new-lease"),
    ]


def test_monitor_restores_the_socket_after_a_busy_period_longer_than_the_lease(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[object] = []
    busy = ApplicationRuntimeUnreachable("Application runtime request failed: timed out")
    same_runtime = {"status": "ready", "runtime_id": "old", "runtime_fingerprint": "fingerprint"}
    runtime = _fake_runtime(
        calls,
        heartbeats=[busy] * 10,
        probes=[busy] * 9 + [same_runtime],
    )

    clock = _run_monitor(monkeypatch, runtime, ticks=10)

    acquired = [call for call in calls if isinstance(call, tuple) and call[0] == "acquire"]
    assert acquired == [("acquire", "127.0.0.1", 9000, 9.0)]
    assert calls[-1] == ("release", "new-lease")
    assert clock.now >= 9.0


def test_monitor_reacquires_listener_after_compatible_runtime_restart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[object] = []
    restarted = ApplicationRuntimeUnreachable("Application runtime request failed: refused")
    new_ready = {"status": "ready", "runtime_id": "new", "runtime_fingerprint": "fingerprint"}
    runtime = _fake_runtime(
        calls,
        heartbeats=[restarted, None],
        probes=[new_ready, new_ready],
    )

    _run_monitor(monkeypatch, runtime, ticks=2)

    assert calls == [
        ("heartbeat", "old-lease", 3.0),
        ("probe", 3.0),
        ("probe", 3.0),
        ("acquire", "127.0.0.1", 9000, 9.0),
        ("heartbeat", "new-lease", 3.0),
        ("release", "new-lease"),
    ]


def test_monitor_exits_instead_of_downgrading_newer_generation(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[object] = []
    newer = {"status": "ready", "runtime_id": "new", "runtime_fingerprint": "new-fingerprint"}
    runtime = _fake_runtime(
        calls,
        heartbeats=[ApplicationRuntimeError("ASGI listener lease does not exist")],
        probes=[newer],
        fingerprint="old-fingerprint",
    )

    with pytest.raises(ApplicationRuntimeStartupError, match="restart the launcher") as raised:
        _run_monitor(monkeypatch, runtime, ticks=5)

    assert raised.value.code == "application_runtime_generation_changed"
    assert [call[0] for call in calls if isinstance(call, tuple)] == ["heartbeat", "probe"]


def test_monitor_reports_a_disabled_app_once_and_serves_again_after_enable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[object] = []
    stopped = ApplicationRuntimeUnreachable("Application runtime request failed: refused")
    ready = {"runtime_id": "new", "runtime_fingerprint": "fingerprint", "status": "ready"}
    runtime = _fake_runtime(calls, heartbeats=[stopped] * 50, probes=[None] * 50)
    disabled = ApplicationRuntimeDisabled(
        DisabledRuntime(
            "myapp", None, Path("marker.json"), "memory bug", disabled_at=1.0, disabled_by="user"
        )
    )
    starts = iter([disabled] * 5 + [ready] * 50)

    def ensure_running() -> object:
        result = next(starts)
        if isinstance(result, Exception):
            raise result
        return result

    runtime.ensure_running = ensure_running

    _run_monitor(monkeypatch, runtime, ticks=16)

    errors = capsys.readouterr().err
    assert errors.count("application_runtime_disabled") == 1
    assert "stackemic runtime enable myapp" in errors
    assert ("acquire", "127.0.0.1", 9000, 9) in calls


def test_monitor_exits_within_one_lease_when_this_launcher_cannot_start_the_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The runtime stopped, and the installed app no longer matches this launcher."""

    calls: list[object] = []
    stopped = ApplicationRuntimeUnreachable("Application runtime request failed: refused")
    runtime = _fake_runtime(calls, heartbeats=[stopped] * 50, probes=[None] * 50)
    stale = ApplicationRuntimeStaleClient(
        "This client cannot start app 'myapp': its captured identity no longer matches.",
        evidence={"app": "myapp"},
    )

    def ensure_running() -> None:
        calls.append("ensure")
        raise stale

    runtime.ensure_running = ensure_running

    with pytest.raises(ApplicationRuntimeStaleClient) as raised:
        _run_monitor(monkeypatch, runtime, ticks=1000)

    assert raised.value is stale
    assert calls.count("ensure") == 1
    assert launcher.time.monotonic() <= 9.0


@pytest.mark.parametrize(
    "error",
    [
        ApplicationRuntimeStaleClient("This client cannot start app 'myapp'."),
        ApplicationRuntimeStartupError(
            "application_runtime_generation_changed",
            "The application runtime now runs a different generation; restart the launcher.",
        ),
    ],
)
def test_main_exits_non_zero_when_the_launcher_can_never_serve_again(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: ApplicationRuntimeStartupError,
) -> None:
    def serve(*args: object, **kwargs: object) -> None:
        raise error

    monkeypatch.setattr(launcher, "resolve_and_serve", serve)

    assert main(["--app", "myapp"]) == 1
    assert f"code={error.code}" in capsys.readouterr().err


def test_run_asgi_remains_an_embedded_app_helper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uvicorn_calls: list[dict[str, object]] = []
    app = object()
    monkeypatch.setattr(
        launcher,
        "_serve",
        lambda target, *, host, port, reload: uvicorn_calls.append(
            {"app": target, "host": host, "port": port, "reload": reload}
        ),
    )

    assert run_asgi(app, host="0.0.0.0", port=9000, reload=True) == 0
    assert uvicorn_calls == [{"app": app, "host": "0.0.0.0", "port": 9000, "reload": True}]


def _lease_runtime(
    *,
    budget: float,
    acquire: object,
    ensure_running: object | None = None,
    progress: dict[str, object] | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        startup_timeout_seconds=budget,
        ensure_running=ensure_running
        or (lambda: {"runtime_id": "one", "runtime_fingerprint": "fingerprint", "pid": 4242}),
        startup_progress=lambda: dict(progress or {}),
        acquire_asgi_listener=acquire,
    )


def test_launcher_fails_within_the_startup_budget_when_the_lease_is_never_granted(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    observed: list[float] = []

    def never_answers(host: str, port: int, *, timeout_seconds: float) -> dict[str, object]:
        observed.append(timeout_seconds)
        real_time.sleep(timeout_seconds)
        raise ApplicationRuntimeBusy("Application runtime request failed: timed out")

    monkeypatch.setattr(launcher, "_PROGRESS_INTERVAL_SECONDS", 0.05)
    monkeypatch.setattr(
        launcher,
        "ApplicationRuntimeClient",
        lambda *, app_name: _lease_runtime(budget=0.3, acquire=never_answers),
    )
    started = real_time.monotonic()

    assert main(["--app", "myapp", "--port", "8011"]) == 1

    assert real_time.monotonic() - started < 0.3 + 5.0
    assert observed == [0.3]
    err = capsys.readouterr().err
    assert "Waiting for listener_lease of 127.0.0.1:8011" in err
    assert "runtime pid 4242" in err
    assert "code=application_runtime_listener_lease_timeout" in err
    assert "operation=listener_lease" in err
    assert f"launcher_pid={os.getpid()}" in err
    assert "runtime_pid=4242" in err


def test_launcher_reports_a_busy_runtime_while_it_waits_for_readiness(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def slow_readiness() -> dict[str, object]:
        real_time.sleep(0.25)
        return {"runtime_id": "one", "runtime_fingerprint": "fingerprint", "pid": 77}

    monkeypatch.setattr(launcher, "_PROGRESS_INTERVAL_SECONDS", 0.05)
    runtime = _lease_runtime(
        budget=5.0,
        ensure_running=slow_readiness,
        progress={"phase": "waiting_for_readiness", "runtime_pid": 77, "runtime_busy": True},
        acquire=lambda host, port, *, timeout_seconds: {
            "host": host,
            "port": port,
            "lease_id": "lease",
            "lease_timeout_seconds": 10,
        },
    )
    monkeypatch.setattr(launcher, "ApplicationRuntimeClient", lambda *, app_name: runtime)
    monkeypatch.setattr(launcher, "_monitor_listener", lambda *_args, **_kwargs: None)

    assert main(["--app", "myapp"]) == 0

    err = capsys.readouterr().err
    assert "Waiting for runtime_readiness (phase=waiting_for_readiness)" in err
    assert "runtime pid 77" in err
    assert "runtime busy (event loop stalled)" in err


def test_launcher_releases_its_lease_within_a_bounded_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[object] = []
    runtime = _fake_runtime(calls, heartbeats=[None])
    released: list[float] = []
    runtime.release_asgi_listener = lambda lease_id, *, timeout_seconds: released.append(
        timeout_seconds
    )

    _run_monitor(monkeypatch, runtime, ticks=1)

    assert released == [3.0]


def test_resolve_and_serve_propagates_runtime_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = SimpleNamespace(
        startup_timeout_seconds=30.0,
        startup_progress=dict,
        ensure_running=lambda: (_ for _ in ()).throw(RuntimeError("not installed")),
    )
    monkeypatch.setattr(
        launcher,
        "ApplicationRuntimeClient",
        lambda *, app_name: runtime,
    )

    with pytest.raises(RuntimeError, match="not installed"):
        resolve_and_serve("unknown")


def test_main_launches_os_user_runtime_listener(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(
        launcher,
        "resolve_and_serve",
        lambda app_name, *, host, port: calls.append((app_name, host, port)),
    )

    result = main(["--app", "myapp", "--host", "0.0.0.0", "--port", "9000"])

    assert result == 0
    assert calls == [("myapp", "0.0.0.0", 9000)]


def test_main_uses_default_host_and_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(
        launcher,
        "resolve_and_serve",
        lambda app_name, *, host, port: calls.append((app_name, host, port)),
    )

    assert main(["--app", "myapp"]) == 0
    assert calls == [("myapp", "127.0.0.1", 8000)]


def test_main_rejects_removed_reload_mode(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--app", "myapp", "--reload"]) == 1
    assert "Unknown argument: --reload" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--unknown"], "Unknown argument"),
        (["--app", "myapp", "--host"], "--host requires a value"),
        (["--app", "myapp", "--port", "not-a-number"], "--port requires an integer"),
    ],
)
def test_main_rejects_invalid_arguments(
    argv: list[str],
    message: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(argv) == 1
    assert message in capsys.readouterr().err


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_main_shows_its_options(flag: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([flag]) == 0
    output = capsys.readouterr().out
    for option in ("--app", "--host", "--port"):
        assert option in output


def test_main_names_the_port_option_when_the_address_is_in_use(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def busy(*args: object, **kwargs: object) -> None:
        raise ApplicationRuntimeAddressInUse("The address 127.0.0.1:8000 is already in use.")

    monkeypatch.setattr(launcher, "resolve_and_serve", busy)

    assert main(["--app", "myapp"]) == 1
    error = capsys.readouterr().err
    assert "127.0.0.1:8000 is already in use" in error
    assert "Use another port with --port" in error


def test_main_ends_without_a_traceback_after_ctrl_c(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The hint appears only when an application runs: a start can be cancelled too."""

    def interrupted(*args: object, **kwargs: object) -> None:
        raise KeyboardInterrupt

    runtime = SimpleNamespace(
        ensure_running=lambda: {"pid": 1}, startup_progress=lambda: {}, startup_timeout_seconds=1
    )
    monkeypatch.setattr(launcher, "ApplicationRuntimeClient", lambda **_: runtime)
    monkeypatch.setattr(launcher, "_lease_listener", lambda *args, **kwargs: {})
    monkeypatch.setattr(launcher, "_monitor_listener", interrupted)

    assert main(["--app", "myapp"]) == 130
    hint = capsys.readouterr().err.strip().rpartition("To stop it: ")[2]
    program, *arguments = shlex.split(hint)
    assert arguments == ["runtime", "stop", "myapp"]
    assert shutil.which(program) or Path(program).is_file()

    runtime.ensure_running = interrupted
    assert main(["--app", "myapp"]) == 130
    assert "still runs" not in capsys.readouterr().err


def test_main_reports_runtime_failure(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        launcher,
        "resolve_and_serve",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("unavailable")),
    )

    assert main(["--app", "myapp"]) == 1
    assert "unavailable" in capsys.readouterr().err


def test_main_infers_app_name_from_script(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(
        launcher,
        "resolve_and_serve",
        lambda app_name, *, host, port: calls.append((app_name, host, port)),
    )
    monkeypatch.setattr(launcher.sys, "argv", ["/bin/myapp-serve", "--port", "9001"])

    assert main() == 0
    assert calls == [("myapp", "127.0.0.1", 9001)]
