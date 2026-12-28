"""Clients that cannot start the app, owner-local failures, and installs that share a runtime.

Several processes share one runtime home per app: MCP launchers, CLI launchers, and
development servers. Each process may come from another installation of the app (another
environment prefix), and a long-lived process may outlive its own environment.
"""

from __future__ import annotations

import http.client
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from stackemic.runtime.application_service import client as runtime_client
from stackemic.runtime.application_service import paths as runtime_paths
from stackemic.runtime.application_service.client import (
    ApplicationRuntimeClient,
    ApplicationRuntimeError,
    ApplicationRuntimeIdentityConflict,
    ApplicationRuntimeStaleClient,
    ApplicationRuntimeStartupError,
    ApplicationRuntimeStopping,
    ApplicationRuntimeUnreachable,
    RuntimeObservation,
    RuntimeStatus,
)
from stackemic.runtime.application_service.coordination import (
    StartupCoordinator,
    StartupFailureScope,
    StartupRole,
    StartupState,
)
from stackemic.runtime.application_service.identity import (
    APPLICATION_RUNTIME_API_VERSION,
    RuntimeIdentityRelation,
    compare_runtime_identities,
    runtime_identity_fingerprint,
)

from tools.test_runtime_isolation import use_account_runtime_root


def _prefix(tmp_path: Path, name: str) -> Path:
    prefix = tmp_path / "installs" / name
    (prefix / "bin").mkdir(parents=True, exist_ok=True)
    return prefix


def _identity(
    prefix: Path,
    *,
    version: str = "1.0.0",
    artifact: str = "digest-one",
    entry_point: str = "shop.app:create_app",
) -> dict[str, Any]:
    return {
        "api_version": APPLICATION_RUNTIME_API_VERSION,
        "app_name": "shop",
        "stackemic_version": "1.0.0",
        "entry_point": entry_point,
        "distribution": "shop" if entry_point else "",
        "distribution_version": version if entry_point else "",
        "artifact_identity": artifact,
        "installed_migration_identity": "migrations-one",
        "execution_identity": {
            "implementation": "cpython",
            "interpreter": str(prefix / "bin" / "python"),
            "prefix": str(prefix),
            "python_version": "3.14.0",
        },
    }


def _client(
    monkeypatch: pytest.MonkeyPatch,
    identity: dict[str, Any],
    *,
    installed: dict[str, Any] | None = None,
) -> ApplicationRuntimeClient:
    """Build a client that captured ``identity``; the installed app is ``installed``."""

    monkeypatch.setattr(runtime_client, "application_runtime_identity", lambda _name: identity)
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=3)
    current = installed if installed is not None else identity
    monkeypatch.setattr(runtime_client, "application_runtime_identity", lambda _name: current)
    return client


def _ready(identity: dict[str, Any], runtime_id: str = "runtime-1") -> dict[str, Any]:
    return {
        "status": "ready",
        "app_name": "shop",
        "runtime_id": runtime_id,
        "runtime_fingerprint": runtime_identity_fingerprint(identity),
        "artifact_identity": identity["artifact_identity"],
        "runtime_identity": identity,
        "schema_attestation": {"verified": True},
        "pid": os.getpid(),
        "process_started_at": 123.0,
        "url": "http://127.0.0.1:4321",
    }


class _Host:
    """One runtime home shared by several clients: at most one runtime runs in it."""

    def __init__(self) -> None:
        self.running: dict[str, Any] | None = None
        self.spawned_by: list[ApplicationRuntimeClient] = []
        self.shutdowns: list[str] = []
        self._lock = threading.Lock()

    def attach(
        self,
        monkeypatch: pytest.MonkeyPatch,
        client: ApplicationRuntimeClient,
    ) -> ApplicationRuntimeClient:
        def observe(**_kwargs: Any) -> RuntimeObservation:
            with self._lock:
                running = self.running
            if running is None:
                return RuntimeObservation(RuntimeStatus.ABSENT)
            return RuntimeObservation(RuntimeStatus.ACTIVE, readiness=running)

        def spawn(_attempt: str) -> SimpleNamespace:
            with self._lock:
                self.spawned_by.append(client)
                assert client.runtime_identity is not None
                self.running = _ready(
                    client.runtime_identity, runtime_id=f"runtime-{len(self.spawned_by)}"
                )
            return SimpleNamespace(pid=4242, poll=lambda: None)

        def shutdown(ready: dict[str, Any], *, reason: str, deadline: float | None = None) -> bool:
            del ready, deadline
            with self._lock:
                self.shutdowns.append(reason)
                self.running = None
            return True

        monkeypatch.setattr(client, "observe", observe)
        monkeypatch.setattr(client, "_spawn_service", spawn)
        monkeypatch.setattr(client, "_conditional_shutdown", shutdown)
        monkeypatch.setattr(client, "_read_startup_error", lambda _attempt: None)
        monkeypatch.setattr(client, "_sleep_until_poll", lambda _deadline: time.sleep(0.005))
        return client


_CLIENT_IN_CALL = threading.local()


def _each_client_runs_its_own_installation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the installed identity the one of the environment of the calling client.

    Two installations live in two processes; each process sees its own environment as the
    installed app. Call this after the clients are built.
    """

    original = ApplicationRuntimeClient.ensure_running

    def ensure_running(self: ApplicationRuntimeClient) -> dict[str, Any]:
        _CLIENT_IN_CALL.identity = self.runtime_identity
        try:
            return original(self)
        finally:
            _CLIENT_IN_CALL.identity = None

    monkeypatch.setattr(ApplicationRuntimeClient, "ensure_running", ensure_running)
    monkeypatch.setattr(
        runtime_client, "application_runtime_identity", lambda _name: _CLIENT_IN_CALL.identity
    )


def _client_log(client: ApplicationRuntimeClient) -> list[dict[str, Any]]:
    path = runtime_paths.client_log_file(client.home)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


# A client that cannot start the installed app never claims startup -------------------------


def test_client_whose_interpreter_was_deleted_never_claims_startup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    identity = _identity(_prefix(tmp_path, "app"))
    host = _Host()
    orphan = host.attach(monkeypatch, _client(monkeypatch, identity))
    valid = host.attach(monkeypatch, _client(monkeypatch, identity))
    interpreter = sys.executable
    deleted = tmp_path / "uninstalled" / "bin" / "python"
    monkeypatch.setattr(sys, "executable", str(deleted))

    with pytest.raises(ApplicationRuntimeStaleClient) as raised:
        orphan.ensure_running()

    message = str(raised.value)
    assert str(deleted) in message
    assert "Restart the MCP client or the command that started this client." in message
    assert raised.value.code == "application_runtime_stale_client"
    assert raised.value.evidence["missing_interpreter"] == str(deleted)
    assert StartupCoordinator("shop").read() is None
    assert host.spawned_by == []
    assert [entry["event"] for entry in _client_log(orphan)] == ["application_runtime_stale_client"]

    monkeypatch.setattr(sys, "executable", interpreter)
    assert valid.ensure_running()["runtime_id"] == "runtime-1"
    assert host.spawned_by == [valid]


def test_client_whose_environment_no_longer_holds_the_app_never_claims_startup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A client built after its app was uninstalled captured an identity with no entry point."""

    use_account_runtime_root(monkeypatch, tmp_path)
    prefix = _prefix(tmp_path, "app")
    uninstalled = _identity(prefix, entry_point="")
    host = _Host()
    orphan = host.attach(monkeypatch, _client(monkeypatch, uninstalled))

    with pytest.raises(ApplicationRuntimeStaleClient, match="is not installed") as raised:
        orphan.ensure_running()

    assert str(prefix) in str(raised.value)
    assert raised.value.evidence["app_installed"] is False
    assert StartupCoordinator("shop").read() is None
    assert host.spawned_by == []


def test_client_with_a_deleted_interpreter_never_replaces_a_running_generation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    running = _identity(_prefix(tmp_path, "app"), artifact="digest-running")
    client = _client(monkeypatch, _identity(_prefix(tmp_path, "app"), artifact="digest-new"))
    monkeypatch.setattr(sys, "executable", str(tmp_path / "uninstalled" / "bin" / "python"))

    with pytest.raises(ApplicationRuntimeStaleClient):
        client.assert_replacement_allowed(_ready(running))


# The owner records whose failure it is; waiters retry only an owner-local failure ------------


def _waiter_count_coordinate(
    monkeypatch: pytest.MonkeyPatch,
) -> threading.Event:
    """Patch coordination so that the returned event is set once a client waits."""

    waiting = threading.Event()
    original = StartupCoordinator.coordinate

    def coordinate(self: StartupCoordinator, **kwargs: Any) -> Any:
        decision = original(self, **kwargs)
        if decision.role is StartupRole.WAITER:
            waiting.set()
        return decision

    monkeypatch.setattr(StartupCoordinator, "coordinate", coordinate)
    return waiting


def _run(client: ApplicationRuntimeClient, outcome: dict[str, Any]) -> threading.Thread:
    def target() -> None:
        try:
            outcome["ready"] = client.ensure_running()
        except BaseException as exc:  # noqa: BLE001 - the test inspects the failure
            outcome["error"] = exc

    thread = threading.Thread(target=target)
    thread.start()
    return thread


def _replace_client_popen(monkeypatch: pytest.MonkeyPatch, popen: Any) -> None:
    """Replace ``Popen`` for the client only: macOS starts programs to read file permissions."""
    monkeypatch.setattr(
        runtime_client, "subprocess", SimpleNamespace(**{**vars(subprocess), "Popen": popen})
    )


def test_waiter_starts_a_new_generation_after_the_owner_could_not_spawn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    identity = _identity(_prefix(tmp_path, "app"))
    host = _Host()
    waiting = _waiter_count_coordinate(monkeypatch)
    spawn_started = threading.Event()

    class _BlockedSpawn(FileNotFoundError):
        pass

    owner = _client(monkeypatch, identity)
    host.attach(monkeypatch, owner)

    def failing_popen(*_args: Any, **_kwargs: Any) -> Any:
        spawn_started.set()
        assert waiting.wait(timeout=5)
        raise _BlockedSpawn(2, "No such file or directory", "/removed/bin/python")

    # The real spawn opens the service log; only the process start fails.
    monkeypatch.setattr(
        owner, "_spawn_service", ApplicationRuntimeClient._spawn_service.__get__(owner)
    )
    _replace_client_popen(monkeypatch, failing_popen)
    waiter = host.attach(monkeypatch, _client(monkeypatch, identity))
    owner_outcome: dict[str, Any] = {}
    waiter_outcome: dict[str, Any] = {}

    owner_thread = _run(owner, owner_outcome)
    assert spawn_started.wait(timeout=5)
    failed_generation = StartupCoordinator("shop").read()
    assert failed_generation is not None
    waiter_thread = _run(waiter, waiter_outcome)
    owner_thread.join(timeout=10)
    waiter_thread.join(timeout=10)

    assert isinstance(owner_outcome.get("error"), ApplicationRuntimeStartupError)
    assert owner_outcome["error"].evidence["failure_scope"] == "owner"
    assert "error" not in waiter_outcome
    assert waiter_outcome["ready"]["runtime_id"] == "runtime-1"
    assert host.spawned_by == [waiter]
    record = StartupCoordinator("shop").read()
    assert record is not None
    assert record.state is StartupState.READY
    assert record.generation != failed_generation.generation


def test_waiters_keep_an_application_failure_and_start_no_new_generation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    identity = _identity(_prefix(tmp_path, "app"))
    host = _Host()
    waiting = _waiter_count_coordinate(monkeypatch)
    owner = host.attach(monkeypatch, _client(monkeypatch, identity))
    waiter = host.attach(monkeypatch, _client(monkeypatch, identity))
    owner_claimed = threading.Event()

    def import_failure(**_kwargs: Any) -> dict[str, Any]:
        owner_claimed.set()
        assert waiting.wait(timeout=5)
        raise ApplicationRuntimeStartupError(
            "application_runtime_import_failed",
            "Importing app 'shop' failed: ModuleNotFoundError: No module named 'shop.models'",
            evidence={"phase": "waiting_for_readiness", "child_pid": 4242},
        )

    monkeypatch.setattr(owner, "_ensure_running_as_owner", import_failure)
    owner_outcome: dict[str, Any] = {}
    waiter_outcome: dict[str, Any] = {}

    owner_thread = _run(owner, owner_outcome)
    assert owner_claimed.wait(timeout=5)
    waiter_thread = _run(waiter, waiter_outcome)
    owner_thread.join(timeout=10)
    waiter_thread.join(timeout=10)

    failure = waiter_outcome.get("error")
    assert isinstance(failure, ApplicationRuntimeStartupError)
    assert failure.code == "application_runtime_import_failed"
    record = StartupCoordinator("shop").read()
    assert record is not None
    assert record.state is StartupState.FAILED
    assert record.failure_scope is StartupFailureScope.RUNTIME
    assert failure.evidence["coordination_generation"] == record.generation
    assert host.spawned_by == []


def test_startup_failure_names_its_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    identity = _identity(_prefix(tmp_path, "app"))
    host = _Host()
    owner = host.attach(monkeypatch, _client(monkeypatch, identity))
    monkeypatch.setattr(
        owner, "_spawn_service", ApplicationRuntimeClient._spawn_service.__get__(owner)
    )

    def refused(*_args: Any, **_kwargs: Any) -> Any:
        raise PermissionError(13, "Permission denied", sys.executable)

    _replace_client_popen(monkeypatch, refused)

    with pytest.raises(ApplicationRuntimeStartupError) as raised:
        owner.ensure_running()

    assert raised.value.evidence["failure_scope"] == "owner"
    assert raised.value.evidence["phase"] == "spawning"
    assert raised.value.evidence["child_pid"] is None
    record = StartupCoordinator("shop").read()
    assert record is not None
    assert record.failure_scope is StartupFailureScope.OWNER
    assert record.failure is not None
    assert record.failure["scope"] == "owner"


# Two installations of one app share one runtime home ---------------------------------------


def test_identity_relation_separates_a_changed_install_from_another_install(
    tmp_path: Path,
) -> None:
    one = _prefix(tmp_path, "one")
    other = _prefix(tmp_path, "other")
    base = _identity(one)

    assert compare_runtime_identities(base, dict(base)) is RuntimeIdentityRelation.SAME
    assert (
        compare_runtime_identities(_identity(one, artifact="digest-two"), base)
        is RuntimeIdentityRelation.CHANGED
    )
    # A venv recreated at the same path with another Python is the same installation.
    rebuilt = _identity(one)
    rebuilt["execution_identity"] = {
        **rebuilt["execution_identity"],
        "interpreter": "/usr/bin/python3.13",
        "python_version": "3.13.1",
    }
    assert compare_runtime_identities(rebuilt, base) is RuntimeIdentityRelation.CHANGED
    assert (
        compare_runtime_identities(_identity(other), base)
        is RuntimeIdentityRelation.OTHER_INSTALLATION
    )
    assert (
        compare_runtime_identities(_identity(other, artifact="digest-two"), base)
        is RuntimeIdentityRelation.OTHER_INSTALLATION
    )
    assert (
        compare_runtime_identities(_identity(other, version="1.1.0"), base)
        is RuntimeIdentityRelation.NEWER
    )
    assert (
        compare_runtime_identities(_identity(other, version="0.9.0"), base)
        is RuntimeIdentityRelation.OLDER
    )


def test_two_installations_do_not_replace_each_other(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    installed_prefix = _prefix(tmp_path, "installed")
    checkout_prefix = _prefix(tmp_path, "checkout")
    host = _Host()
    installed = host.attach(
        monkeypatch, _client(monkeypatch, _identity(installed_prefix, artifact="digest-wheel"))
    )
    checkout = host.attach(
        monkeypatch, _client(monkeypatch, _identity(checkout_prefix, artifact="digest-editable"))
    )
    _each_client_runs_its_own_installation(monkeypatch)

    first = installed.ensure_running()
    for _ in range(3):
        with pytest.raises(ApplicationRuntimeIdentityConflict) as raised:
            checkout.ensure_running()
        assert installed.ensure_running() == first

    conflict = raised.value
    assert conflict.code == "application_runtime_identity_conflict"
    assert str(installed_prefix) in str(conflict)
    assert str(checkout_prefix) in str(conflict)
    assert "stackemic runtime stop shop" in str(conflict)
    assert conflict.evidence["running_installation"]["prefix"] == str(installed_prefix)
    assert conflict.evidence["client_installation"]["prefix"] == str(checkout_prefix)
    assert host.spawned_by == [installed]
    assert host.shutdowns == []
    events = [entry for entry in _client_log(checkout) if entry["event"].endswith("conflict")]
    assert len(events) == 1
    assert events[0]["event"] == "application_runtime_identity_conflict"
    assert events[0]["client_identity"]["execution_identity"]["prefix"] == str(checkout_prefix)
    assert events[0]["running_identity"]["execution_identity"]["prefix"] == str(installed_prefix)


def test_runtime_of_a_removed_installation_is_replaced(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    removed = tmp_path / "installs" / "removed"
    host = _Host()
    host.running = _ready(_identity(removed, artifact="digest-removed"), runtime_id="old")
    client = host.attach(monkeypatch, _client(monkeypatch, _identity(_prefix(tmp_path, "new"))))

    assert client.ensure_running()["runtime_id"] == "runtime-1"
    assert host.shutdowns == ["upgrade_handoff"]
    assert host.spawned_by == [client]


def test_newer_installation_replaces_an_older_one_that_then_refuses_to_downgrade(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    host = _Host()
    old_identity = _identity(_prefix(tmp_path, "old"), version="1.0.0")
    new_identity = _identity(_prefix(tmp_path, "new"), version="1.1.0", artifact="digest-two")
    old = host.attach(monkeypatch, _client(monkeypatch, old_identity))
    new = host.attach(monkeypatch, _client(monkeypatch, new_identity))
    _each_client_runs_its_own_installation(monkeypatch)

    old.ensure_running()
    assert new.ensure_running()["runtime_id"] == "runtime-2"
    with pytest.raises(ApplicationRuntimeError, match="newer generation"):
        old.ensure_running()

    assert host.spawned_by == [old, new]
    assert host.shutdowns == ["upgrade_handoff"]
    assert StartupCoordinator("shop").read().state is StartupState.READY


def test_runtime_stop_may_stop_the_runtime_of_another_installation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    running = _ready(_identity(_prefix(tmp_path, "installed"), artifact="digest-wheel"))
    client = _client(monkeypatch, _identity(_prefix(tmp_path, "checkout"), artifact="digest-two"))

    with pytest.raises(ApplicationRuntimeIdentityConflict):
        client.assert_replacement_allowed(running)
    assert client.assert_stop_allowed(running) is None


def test_runtime_stop_refuses_a_stale_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    prefix = _prefix(tmp_path, "app")
    client = _client(
        monkeypatch,
        _identity(prefix, artifact="digest-captured"),
        installed=_identity(prefix, artifact="digest-installed"),
    )

    with pytest.raises(ApplicationRuntimeStaleClient):
        client.assert_stop_allowed(_ready(_identity(prefix, artifact="digest-installed")))


def test_waiter_retries_an_owner_local_failure_only_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    host = _Host()
    waiter = host.attach(monkeypatch, _client(monkeypatch, _identity(_prefix(tmp_path, "app"))))
    decisions: list[str] = []
    claim = StartupCoordinator.coordinate

    def owner_always_fails(self: StartupCoordinator, **_kwargs: Any) -> Any:
        # Every owner that the waiter meets fails for a reason of its own.
        other = StartupCoordinator("shop")
        claimed = claim(other).record
        failed = other.publish_failed(
            claimed.generation,
            code="application_runtime_startup_failed",
            message="spawn failed: FileNotFoundError",
            scope=StartupFailureScope.OWNER,
        )
        decisions.append(failed.generation)
        return SimpleNamespace(role=StartupRole.FAILED, record=failed)

    monkeypatch.setattr(StartupCoordinator, "coordinate", owner_always_fails)

    with pytest.raises(ApplicationRuntimeStartupError) as raised:
        waiter.ensure_running()

    assert len(decisions) == 2
    assert raised.value.evidence["coordination_generation"] == decisions[-1]
    assert host.spawned_by == []


def test_a_service_log_that_cannot_be_written_is_a_runtime_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The runtime home is shared: a failure to write it is no failure of the owner alone."""

    use_account_runtime_root(monkeypatch, tmp_path)
    owner = _Host().attach(monkeypatch, _client(monkeypatch, _identity(_prefix(tmp_path, "app"))))
    monkeypatch.setattr(
        owner, "_spawn_service", ApplicationRuntimeClient._spawn_service.__get__(owner)
    )

    unwritable = tmp_path / "missing-runtime-home" / "service.log"
    monkeypatch.setattr(runtime_client, "service_log_file", lambda _home: unwritable)

    with pytest.raises(ApplicationRuntimeStartupError) as raised:
        owner.ensure_running()

    assert raised.value.evidence["failure_scope"] == "runtime"
    record = StartupCoordinator("shop").read()
    assert record is not None and record.failure_scope is StartupFailureScope.RUNTIME


def test_a_stopping_runtime_answer_is_retryable_for_the_python_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from email.message import Message
    from io import BytesIO
    from urllib.error import HTTPError

    use_account_runtime_root(monkeypatch, tmp_path)
    client = _client(monkeypatch, _identity(_prefix(tmp_path, "app")))
    monkeypatch.setattr(
        client,
        "_service_info",
        lambda **_kwargs: SimpleNamespace(base_url="http://127.0.0.1:4321", token="secret"),
    )
    body = BytesIO(
        json.dumps(
            {
                "code": "application_runtime_stopping",
                "error": "The application runtime stopped before this request ended; retry it.",
                "retryable": True,
            }
        ).encode()
    )

    class _Opener:
        def open(self, request: Any, timeout: float) -> Any:
            del timeout
            raise HTTPError(request.full_url, 503, "Service Unavailable", Message(), body)

    monkeypatch.setattr(runtime_client, "build_opener", lambda *_args: _Opener())

    with pytest.raises(ApplicationRuntimeStopping, match="retry it") as raised:
        client._request("POST", "/_stackemic/runtime/cli", {})

    assert isinstance(raised.value, ApplicationRuntimeUnreachable)
    assert raised.value.code == "application_runtime_stopping"
    assert raised.value.retryable is True


@pytest.mark.parametrize(
    "failure",
    [http.client.IncompleteRead(b""), http.client.BadStatusLine("")],
    ids=["response-cut", "no-status-line"],
)
def test_a_connection_that_the_runtime_closes_mid_request_is_a_clear_runtime_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: http.client.HTTPException,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = _client(monkeypatch, _identity(_prefix(tmp_path, "app")))
    monkeypatch.setattr(
        client,
        "_service_info",
        lambda **_kwargs: SimpleNamespace(base_url="http://127.0.0.1:4321", token="secret"),
    )

    class _Response:
        def read(self) -> bytes:
            raise failure

        def close(self) -> None:
            pass

    class _Opener:
        def open(self, request: Any, timeout: float) -> Any:
            del request, timeout
            if isinstance(failure, http.client.IncompleteRead):
                return _Response()
            raise failure

    monkeypatch.setattr(runtime_client, "build_opener", lambda *_args: _Opener())

    with pytest.raises(ApplicationRuntimeError, match="closed the connection") as raised:
        client._request("POST", "/_stackemic/runtime/cli", {})

    # The request may have run: it is never retried as an unreachable runtime.
    assert not isinstance(raised.value, ApplicationRuntimeUnreachable)
    assert type(failure).__name__ in str(raised.value)
    assert "run it again" in str(raised.value)
