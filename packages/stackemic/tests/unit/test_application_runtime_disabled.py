"""The persistent marker that keeps one application runtime stopped until a user enables it."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import psutil
import pytest
from stackemic.runtime.application_service import (
    ApplicationRuntimeClient,
    ApplicationRuntimeControlError,
    ApplicationRuntimeDisabled,
    ApplicationRuntimeStartupError,
    app_registry,
    disable_application_runtime,
    enable_application_runtime,
)
from stackemic.runtime.application_service import paths as runtime_paths
from stackemic.runtime.application_service import service as service_module
from stackemic.runtime.application_service.coordination import (
    StartupCoordinator,
    runtime_lifecycle_lock,
)
from stackemic.runtime.application_service.disabled import (
    MAX_REASON_CHARACTERS,
    read_disabled_runtime,
)
from stackemic.runtime.application_service.service_lock import ServiceLock
from stackemic.tooling.commands.runtime import handle_runtime
from stackemic.tooling.parser import build_parser
from stackemic.tooling.testing import isolated_application_runtime

from tools.test_runtime_isolation import use_account_runtime_root, use_installed_app_identity

APP = "shop"
_ATTEMPT = "00000000-0000-4000-8000-0000000000bb"
posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX signals and modes")


@pytest.fixture
def account_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    home = tmp_path / "account"
    use_account_runtime_root(monkeypatch, home)
    monkeypatch.delenv("STACKEMIC_RUNTIME_PROFILE", raising=False)
    use_installed_app_identity(monkeypatch)
    return home


def _marker(profile: str | None = None) -> Path:
    return runtime_paths.disabled_runtime_file(runtime_paths.profile_runtime_home(APP, profile))


def _run(capsys: pytest.CaptureFixture[str], *arguments: str) -> tuple[int, dict[str, Any]]:
    code = handle_runtime(build_parser().parse_args(["runtime", *arguments]))
    return code, json.loads(capsys.readouterr().out)


@posix_only
def test_the_marker_is_private_and_outside_the_cache(account_home: Path) -> None:
    disable_application_runtime(APP, timeout_seconds=5.0, reason="memory bug while indexing")

    marker = _marker()
    assert marker.is_relative_to(account_home)
    assert not marker.is_relative_to(runtime_paths.runtime_home(APP).parents[1])
    assert marker.stat().st_mode & 0o777 == 0o600
    assert marker.parent.stat().st_mode & 0o777 == 0o700
    payload = json.loads(marker.read_text(encoding="utf-8"))
    assert payload == {
        "source": "stackemic-application-runtime",
        "app_name": APP,
        "reason": "memory bug while indexing",
        "disabled_at": pytest.approx(time.time(), abs=60),
        "disabled_by": "user",
    }


@posix_only
def test_the_marker_does_not_follow_the_xdg_variables_of_one_process(
    account_home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A supervisor and an agent start with different variables and must read one marker."""

    before = _marker()
    for name in ("XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "HOME"):
        monkeypatch.setenv(name, str(tmp_path / "elsewhere"))

    assert _marker() == before


def test_disable_and_enable_are_idempotent(
    account_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, first = _run(capsys, "disable", APP, "--reason", "first")
    assert code == 0
    assert first["operation"] == "runtime.disable"
    assert first["outcome"] == "disabled"
    assert first["status"] == "stopped"
    assert first["changed"] is True
    assert first["stop"]["outcome"] == "absent"
    assert first["profile"] is None
    assert first["runtime_home"] == str(runtime_paths.runtime_home(APP))

    code, second = _run(capsys, "disable", APP, "--reason", "second")
    assert code == 0
    assert second["disabled"]["reason"] == "second"
    # The app is disabled since the first call; only its reason changed.
    assert second["disabled"]["disabled_at"] == first["disabled"]["disabled_at"]

    code, kept = _run(capsys, "disable", APP)
    assert (code, kept["changed"], kept["disabled"]["reason"]) == (0, False, "second")

    code, enabled = _run(capsys, "enable", APP)
    assert (code, enabled["outcome"], enabled["changed"]) == (0, "enabled", True)
    assert enabled["operation"] == "runtime.enable"
    code, again = _run(capsys, "enable", APP)
    assert (code, again["outcome"], again["changed"]) == (0, "enabled", False)


def test_status_shows_the_disabled_object_beside_the_process_state(
    account_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(capsys, "status", APP)[1]["disabled"] is None
    _run(capsys, "disable", APP, "--reason", "memory bug")

    code, status = _run(capsys, "status", APP)

    assert code == 0
    assert status["status"] == "absent"
    assert status["disabled"]["reason"] == "memory bug"
    assert status["disabled"]["disabled_by"] == "user"
    assert status["disabled"]["marker"] == str(_marker())


@pytest.mark.parametrize(
    ("given", "stored"),
    [
        ("  two\nlines\there ", "two lines here"),
        ("\x1b[31mred", "[31mred"),
        ("   ", None),
    ],
)
def test_the_reason_is_one_printable_line(
    account_home: Path, given: str, stored: str | None
) -> None:
    receipt = disable_application_runtime(APP, timeout_seconds=5.0, reason=given)

    assert receipt["disabled"]["reason"] == stored


def test_a_long_reason_is_refused_before_the_marker_exists(
    account_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, receipt = _run(capsys, "disable", APP, "--reason", "x" * (MAX_REASON_CHARACTERS + 1))

    assert code == 2
    assert receipt["code"] == "application_runtime_disable_reason_invalid"
    assert not _marker().exists()


def test_a_client_refuses_with_the_reason_and_the_enable_command(
    account_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = ApplicationRuntimeClient(app_name=APP)
    monkeypatch.setattr(client, "_spawn_service", lambda _attempt: pytest.fail("it started"))
    disable_application_runtime(APP, timeout_seconds=5.0, reason="memory bug while indexing")

    with pytest.raises(ApplicationRuntimeDisabled) as raised:
        client.ensure_running()

    error = raised.value
    assert isinstance(error, ApplicationRuntimeStartupError)
    assert error.code == "application_runtime_disabled"
    assert error.retryable is False
    message = str(error)
    assert message.startswith(
        f"application_runtime_disabled: Application '{APP}' is disabled since "
    )
    assert ": memory bug while indexing." in message
    assert "A user disabled it" in message
    assert message.endswith(f"stackemic runtime enable {APP}")
    assert error.evidence["disabled"]["reason"] == "memory bug while indexing"
    # A refusal claims no startup, so it leaves no failure for other clients.
    assert StartupCoordinator(APP).read() is None


def test_one_profile_does_not_disable_another(
    account_home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("STACKEMIC_RUNTIME_PROFILE", "alice")

    code, receipt = _run(capsys, "disable", APP)
    assert (code, receipt["profile"]) == (0, "alice")

    disabled = read_disabled_runtime(APP, "alice")
    assert disabled is not None
    assert disabled.message().endswith(f"stackemic runtime enable {APP} --profile alice")
    assert read_disabled_runtime(APP, None) is None
    assert read_disabled_runtime(APP, "bob") is None


def test_an_isolated_runtime_has_its_own_marker(account_home: Path) -> None:
    disable_application_runtime(APP, timeout_seconds=5.0, reason="account")

    with isolated_application_runtime() as root:
        assert read_disabled_runtime(APP, None) is None
        disable_application_runtime(APP, timeout_seconds=5.0, reason="isolated")
        assert _marker().is_relative_to(root)
        enable_application_runtime(APP)

    account = read_disabled_runtime(APP, None)
    assert account is not None
    assert account.reason == "account"


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"not json",
        b"[]",
        b'{"source": "stackemic-application-runtime"}',
        b"\xff\xfe",
        json.dumps(
            {
                "source": "stackemic-application-runtime",
                "app_name": "another",
                "reason": None,
                "disabled_at": 1.0,
                "disabled_by": "user",
            }
        ).encode(),
        json.dumps(
            {
                "source": "stackemic-application-runtime",
                "app_name": APP,
                "reason": None,
                "disabled_at": 1e300,
                "disabled_by": "user",
            }
        ).encode(),
    ],
)
def test_an_invalid_marker_refuses_the_start_and_enable_repairs_it(
    account_home: Path, content: bytes
) -> None:
    marker = _marker()
    marker.parent.mkdir(mode=0o700, parents=True)
    marker.write_bytes(content)
    marker.chmod(0o600)

    with pytest.raises(ApplicationRuntimeDisabled) as raised:
        ApplicationRuntimeClient(app_name=APP).ensure_running()

    assert str(marker) in str(raised.value)
    assert str(raised.value).endswith(f"stackemic runtime enable {APP}")
    assert enable_application_runtime(APP)["changed"] is True
    assert read_disabled_runtime(APP, None) is None


@posix_only
def test_a_public_marker_counts_as_disabled(account_home: Path) -> None:
    disable_application_runtime(APP, timeout_seconds=5.0)
    _marker().chmod(0o644)

    disabled = read_disabled_runtime(APP, None)

    assert disabled is not None
    assert disabled.error is not None


@posix_only
@pytest.mark.parametrize("mode", [["--supervised"], ["--startup-attempt", _ATTEMPT]])
def test_the_service_exits_normally_without_loading_a_disabled_app(
    account_home: Path, monkeypatch: pytest.MonkeyPatch, mode: list[str]
) -> None:
    monkeypatch.chdir(account_home.parent)
    monkeypatch.setattr(service_module, "_redirect_output_to_log", lambda _path: None)
    monkeypatch.setattr(app_registry, "resolve_app", lambda _name: pytest.fail("it loaded"))
    disable_application_runtime(APP, timeout_seconds=5.0, reason="memory bug")

    # A supervisor restarts an abnormal exit and marks a non-zero exit as failed.
    assert service_module.main(["--app", APP, *mode]) == 0

    home = runtime_paths.runtime_home(APP)
    error = json.loads(runtime_paths.startup_error_file(home).read_text(encoding="utf-8"))
    assert error["code"] == "application_runtime_disabled"
    assert "memory bug" in error["message"]
    assert not ServiceLock(runtime_paths.service_lock_file(home)).is_held()
    enable_application_runtime(APP)
    # The refused start released the lease that disable and the next start need.
    disable_application_runtime(APP, timeout_seconds=5.0)


_FAKE_SERVICE = """
import signal, sys, time
from stackemic.runtime.application_service.maintenance import acquire_maintenance_lease
from stackemic.runtime.application_service.paths import runtime_home, service_lock_file
from stackemic.runtime.application_service import paths
from stackemic.runtime.application_service.service_lock import ServiceLock

_module, app, account, lease_seconds, ignore_sigterm = sys.argv[1:]
paths._os_user_home = lambda: __import__("pathlib").Path(account)
if ignore_sigterm == "1":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
lease = acquire_maintenance_lease(app, timeout_seconds=1.0) if float(lease_seconds) else None
if lease is not None:
    print("lease", flush=True)
    time.sleep(float(lease_seconds))
lock = ServiceLock(service_lock_file(runtime_home(app)))
assert lock.acquire(timeout_seconds=5.0)
if lease is not None:
    lease.release()
print("locked", flush=True)
time.sleep(120)
"""


@contextmanager
def _unresponsive_service(
    account: Path, *, lease_seconds: float = 0, ignore_sigterm: bool = False
) -> Iterator[subprocess.Popen[str]]:
    """A runtime process that holds its locks and never answers."""

    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            _FAKE_SERVICE,
            "stackemic.runtime.application_service.service",
            APP,
            str(account),
            str(lease_seconds),
            "1" if ignore_sigterm else "0",
        ],
        stdout=subprocess.PIPE,
        text=True,
        env={k: v for k, v in os.environ.items() if k != "STACKEMIC_ISOLATED_RUNTIME_ROOT"},
    )
    try:
        assert process.stdout is not None
        assert process.stdout.readline().strip() == ("lease" if lease_seconds else "locked")
        yield process
    finally:
        with process:
            process.kill()
            process.wait(timeout=10)


@posix_only
@pytest.mark.parametrize(("ignore_sigterm", "signal"), [(False, "terminate"), (True, "kill")])
def test_disable_ends_a_runtime_that_does_not_answer(
    account_home: Path, ignore_sigterm: bool, signal: str
) -> None:
    with _unresponsive_service(account_home, ignore_sigterm=ignore_sigterm) as process:
        receipt = disable_application_runtime(APP, timeout_seconds=6.0, reason="50 GB of RAM")

        assert receipt["stop"] == {
            "outcome": "stopped",
            "forced": True,
            "pid": process.pid,
            "signal": signal,
        }
        assert not psutil.pid_exists(process.pid) or process.poll() is not None
    assert not ServiceLock(
        runtime_paths.service_lock_file(runtime_paths.runtime_home(APP))
    ).is_held()


@posix_only
def test_disable_stops_a_start_that_passed_its_check_before_the_marker_existed(
    account_home: Path,
) -> None:
    """A supervisor start takes no lifecycle lock: only its maintenance lease shows it."""

    with _unresponsive_service(account_home, lease_seconds=1.5) as process:
        receipt = disable_application_runtime(APP, timeout_seconds=15.0)

        assert receipt["stop"]["pid"] == process.pid
        process.wait(timeout=5)


def test_a_stop_that_fails_keeps_the_marker_and_says_that_the_app_can_still_run(
    account_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home = runtime_paths.runtime_home(APP)
    # This test process holds the lock. It is not a runtime service, so nothing may signal it.
    foreign = ServiceLock(runtime_paths.service_lock_file(home))
    assert foreign.acquire() is True
    try:
        code, receipt = _run(capsys, "disable", APP, "--timeout", "1")
    finally:
        foreign.release()

    assert code == 2
    assert receipt["code"] == "application_runtime_stop_timeout"
    assert receipt["outcome"] == "failed"
    assert "is disabled, but its runtime can still run" in receipt["error"]["message"]
    assert receipt["disabled"]["disabled_by"] == "user"
    assert _marker().exists()


def test_disable_writes_the_marker_before_it_waits_for_the_lifecycle_lock(
    account_home: Path,
) -> None:
    with runtime_lifecycle_lock(APP, timeout_seconds=10.0):
        with pytest.raises(ApplicationRuntimeControlError) as raised:
            disable_application_runtime(APP, timeout_seconds=0.5)

    assert raised.value.code == "application_runtime_coordination_timeout"
    assert read_disabled_runtime(APP, None) is not None


def test_a_client_that_starts_the_app_cancels_its_start(
    account_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = ApplicationRuntimeClient(app_name=APP)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])

    def spawn(_attempt: str) -> subprocess.Popen[bytes]:
        marker = _marker()
        marker.parent.mkdir(mode=0o700, parents=True)
        marker.write_text("{}", encoding="utf-8")
        return child

    monkeypatch.setattr(client, "_spawn_service", spawn)
    started = time.monotonic()
    try:
        with pytest.raises(ApplicationRuntimeDisabled) as raised:
            client.ensure_running()
    finally:
        child.kill()
        child.wait(timeout=10)

    assert time.monotonic() - started < 30
    assert raised.value.evidence["child_cleanup"] == "terminated"
    with runtime_lifecycle_lock(APP, timeout_seconds=10.0):
        pass
