"""Terminal startup causes of the persistent application runtime.

An application that fails while it imports must leave its real exception in the
startup error record, in the coordination failure record, in the service log, and
in the launcher message.
"""

from __future__ import annotations

import json
import os
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from stackemic.runtime.application_service import (
    ApplicationRuntimeClient,
    app_registry,
    file_exports,
)
from stackemic.runtime.application_service import client as runtime_client_module
from stackemic.runtime.application_service import paths as runtime_paths
from stackemic.runtime.application_service import service as service_module
from stackemic.runtime.application_service.coordination import (
    StartupCoordinator,
    StartupOwnerIdentity,
    StartupRecord,
    StartupState,
)
from stackemic.runtime.application_service.service import main as service_main
from stackemic.runtime.application_service.startup_cause import (
    describe_startup_cause,
    format_startup_cause,
    read_startup_cause,
)

from tools.test_runtime_isolation import use_account_runtime_root

posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX ownership and modes")


class _WheelDistribution:
    def __init__(self, root: Path, name: str) -> None:
        self.root = root
        self.metadata = {"Name": name}
        self.version = "1.0.0"
        self._path = root / f"{name}-1.0.dist-info"

    def locate_file(self, relative: object) -> Path:
        return self.root / str(relative)

    def read_text(self, _filename: str) -> None:
        return None


def _payload(root: Path, modules: dict[str, str]) -> _WheelDistribution:
    distribution = _WheelDistribution(root, "shop")
    directory = (
        root / file_exports.PAYLOAD_DIRECTORY / file_exports.application_payload_key("shop", "shop")
    )
    directory.mkdir(parents=True)
    for name, body in modules.items():
        (directory / f"{name}.py").write_text(body, encoding="utf-8")
    return distribution


def _load(distribution: _WheelDistribution) -> Any:
    return file_exports.load_application_export(
        SimpleNamespace(name="shop", value=file_exports.APPLICATION_EXPORT_VALUE, dist=distribution)
    )


@pytest.fixture()
def private_modules():
    before = set(sys.modules)
    yield
    for name in set(sys.modules) - before:
        if name.startswith(file_exports.PRIVATE_NAMESPACE_PREFIX) or name in {"app", "settings"}:
            sys.modules.pop(name, None)


def _import_failure(tmp_path: Path, modules: dict[str, str]) -> ImportError:
    with pytest.raises(ImportError) as raised:
        _load(_payload(tmp_path, modules))
    return raised.value


# --- describing the exception chain -----------------------------------------


def test_import_failure_cause_names_root_exception_and_app_line(
    tmp_path: Path, private_modules
) -> None:
    failure = _import_failure(tmp_path, {"app": "VALUE = 1\nraise RuntimeError('boom')\n"})

    cause = describe_startup_cause(failure)

    assert cause["type"] == "RuntimeError"
    assert cause["message"] == "boom"
    assert [link["type"] for link in cause["chain"]] == ["ImportError", "RuntimeError"]
    assert 'app.py", line 2' in cause["traceback"]
    assert "RuntimeError: boom" in cause["traceback"]


def test_import_failure_cause_reaches_a_sibling_module_two_levels_deep(
    tmp_path: Path, private_modules
) -> None:
    failure = _import_failure(
        tmp_path,
        {
            "app": "from settings import KEY\napi = KEY\n",
            "settings": "import os\nKEY = os.environ['SHOP_MISSING_KEY_FOR_TEST']\n",
        },
    )

    cause = describe_startup_cause(failure)

    assert cause["type"] == "KeyError"
    assert cause["message"] == "'SHOP_MISSING_KEY_FOR_TEST'"
    assert 'settings.py", line 2' in cause["traceback"]
    assert 'app.py", line 1' in cause["traceback"]


def test_import_wrapper_message_names_the_root_exception(tmp_path: Path, private_modules) -> None:
    failure = _import_failure(tmp_path, {"app": "raise RuntimeError('boom')\n"})

    assert str(failure).startswith("Application source file failed to execute: ")
    assert str(failure).endswith("app.py: RuntimeError: boom")
    assert isinstance(failure.__cause__, RuntimeError)


def test_system_exit_at_import_time_propagates_unwrapped(tmp_path: Path, private_modules) -> None:
    with pytest.raises(SystemExit) as raised:
        _load(_payload(tmp_path, {"app": "raise SystemExit(7)\n"}))

    assert raised.value.code == 7


def test_cause_follows_implicit_context_unless_it_is_suppressed() -> None:
    try:
        try:
            raise KeyError("inner")
        except KeyError:
            raise ValueError("outer")
    except ValueError as exc:
        implicit = describe_startup_cause(exc)
    try:
        try:
            raise KeyError("inner")
        except KeyError:
            raise ValueError("outer") from None
    except ValueError as exc:
        suppressed = describe_startup_cause(exc)

    assert implicit["type"] == "KeyError"
    assert [link["type"] for link in implicit["chain"]] == ["ValueError", "KeyError"]
    assert suppressed["type"] == "ValueError"
    assert [link["type"] for link in suppressed["chain"]] == ["ValueError"]


def test_cause_of_a_cyclic_chain_terminates() -> None:
    first = RuntimeError("first")
    second = ValueError("second")
    first.__cause__ = second
    second.__cause__ = first

    cause = describe_startup_cause(first)

    assert [link["type"] for link in cause["chain"]] == ["RuntimeError", "ValueError"]
    assert cause["type"] == "ValueError"


def test_cause_is_bounded_for_the_private_records() -> None:
    def chained(level: int) -> None:
        if not level:
            raise KeyError("root" + "x" * 50_000)
        try:
            chained(level - 1)
        except (KeyError, RuntimeError) as exc:
            raise RuntimeError("x" * 50_000) from exc

    try:
        chained(20)
    except RuntimeError as exc:
        cause = describe_startup_cause(exc)

    encoded = json.dumps(cause)
    assert len(encoded) < 24 * 1024
    assert len(cause["chain"]) == 8
    assert cause["chain"][0]["type"] == "RuntimeError"
    assert cause["chain"][-1]["type"] == "KeyError"
    assert cause["type"] == "KeyError"
    assert cause["message"].startswith("'root")
    assert cause["message"].endswith("[truncated]")
    assert cause["traceback"].startswith("[traceback truncated]")
    assert cause["traceback"].rstrip().endswith("[truncated]")
    assert read_startup_cause(cause) == cause


def test_cause_formats_type_and_message() -> None:
    assert format_startup_cause({"type": "RuntimeError", "message": "boom"}) == (
        "RuntimeError: boom"
    )
    assert format_startup_cause({"type": "RuntimeError", "message": ""}) == "RuntimeError"


@pytest.mark.parametrize(
    "value",
    [
        None,
        "RuntimeError: boom",
        {},
        {"type": "", "message": "boom", "chain": [], "traceback": ""},
        {"type": "RuntimeError", "message": 1, "chain": [], "traceback": ""},
        {"type": "RuntimeError", "message": "boom", "chain": "x", "traceback": ""},
        {"type": "RuntimeError", "message": "boom", "chain": [{"type": 1}], "traceback": ""},
        {"type": "RuntimeError", "message": "boom", "chain": [], "traceback": None},
        {"type": "RuntimeError", "message": "boom", "chain": [], "traceback": "", "x": 1},
    ],
)
def test_cause_reader_rejects_malformed_values(value: object) -> None:
    assert read_startup_cause(value) is None


# --- the runtime service records the cause -----------------------------------


def _fail_with_import_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    distribution = _payload(tmp_path / "wheel", {"app": "raise RuntimeError('boom')\n"})
    monkeypatch.setattr(app_registry, "resolve_app", lambda _app: _load(distribution))


@pytest.fixture()
def runtime_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, private_modules) -> Path:
    use_account_runtime_root(monkeypatch, tmp_path / "account")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(service_module, "_redirect_output_to_log", lambda _path: None)
    return runtime_paths.runtime_home("shop")


@posix_only
def test_service_records_import_cause_and_prints_its_traceback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    runtime_root: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _fail_with_import_error(monkeypatch, tmp_path)
    attempt = str(uuid.uuid4())

    assert service_main(["--app", "shop", "--startup-attempt", attempt]) == 1

    error = json.loads(runtime_paths.startup_error_file(runtime_root).read_text(encoding="utf-8"))
    assert error["type"] == "ImportError"
    assert error["message"].endswith("app.py: RuntimeError: boom")
    assert error["cause"]["type"] == "RuntimeError"
    assert error["cause"]["message"] == "boom"
    assert 'app.py", line 1' in error["cause"]["traceback"]
    stderr = capsys.readouterr().err
    assert "Traceback (most recent call last)" in stderr
    assert "RuntimeError: boom" in stderr
    assert 'app.py", line 1' in stderr


@posix_only
def test_supervised_service_publishes_import_cause_in_its_failure_record(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, runtime_root: Path
) -> None:
    _fail_with_import_error(monkeypatch, tmp_path)

    assert service_main(["--app", "shop", "--supervised"]) == 1

    record = StartupCoordinator("shop").read()
    assert record is not None and record.failure is not None
    assert record.state is StartupState.FAILED
    assert record.failure["cause"]["type"] == "RuntimeError"
    assert record.failure["cause"]["message"] == "boom"
    assert 'app.py", line 1' in record.failure["cause"]["traceback"]


@posix_only
def test_maintenance_failure_record_carries_its_cause(
    monkeypatch: pytest.MonkeyPatch, runtime_root: Path
) -> None:
    from stackemic.runtime.application_service import maintenance_lease

    with maintenance_lease("shop", timeout_seconds=10.0):
        assert service_main(["--app", "shop", "--startup-attempt", str(uuid.uuid4())]) == 1

    error = json.loads(runtime_paths.startup_error_file(runtime_root).read_text(encoding="utf-8"))
    assert error["code"] == "application_runtime_maintenance_unavailable"
    assert error["cause"]["chain"][0] == {"type": error["type"], "message": error["message"]}
    assert error["cause"]["type"] == "ExclusiveFileLockError"


# --- the launcher renders the cause ------------------------------------------


def _cause() -> dict[str, Any]:
    return {
        "type": "RuntimeError",
        "message": "boom",
        "chain": [
            {"type": "ImportError", "message": "Application source file failed to execute"},
            {"type": "RuntimeError", "message": "boom"},
        ],
        "traceback": 'File "/app.py", line 1\nRuntimeError: boom\n',
    }


def _write_error(client: ApplicationRuntimeClient, attempt: str, **overrides: Any) -> None:
    client.home.mkdir(parents=True, exist_ok=True)
    client.home.chmod(0o700)
    payload = {
        "source": "stackemic-application-runtime",
        "app_name": "shop",
        "startup_attempt_id": attempt,
        "code": "application_runtime_startup_failed",
        "message": "Application source file failed to execute: /app.py: RuntimeError: boom",
        "recorded_at": time.time(),
        "type": "ImportError",
        "cause": _cause(),
    }
    payload.update(overrides)
    path = runtime_paths.startup_error_file(client.home)
    path.write_text(json.dumps(payload), encoding="utf-8")
    path.chmod(0o600)


@posix_only
def test_client_reads_the_recorded_cause(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")
    attempt = str(uuid.uuid4())
    _write_error(client, attempt)

    error = client._read_startup_error(attempt)

    assert error is not None
    assert error["cause"] == _cause()


@posix_only
@pytest.mark.parametrize("cause", ["RuntimeError: boom", {"type": "RuntimeError"}])
def test_client_rejects_a_startup_error_with_a_malformed_cause(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cause: object
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")
    attempt = str(uuid.uuid4())
    _write_error(client, attempt, cause=cause)

    assert client._read_startup_error(attempt) is None


def test_startup_failure_message_shows_root_cause_and_not_stale_probe_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")
    attempt = runtime_client_module._StartupAttempt(
        startup_attempt_id=str(uuid.uuid4()),
        last_error="Unable to read the application runtime service metadata file",
        startup_error={
            "code": "application_runtime_startup_failed",
            "message": "Application source file failed to execute: /app.py: RuntimeError: boom",
            "recorded_at": 1.0,
            "type": "ImportError",
            "cause": _cause(),
        },
    )

    error = client._startup_failure("application_runtime_startup_failed", attempt)

    message = str(error)
    assert "cause=RuntimeError: boom." in message
    assert "cause=None" not in message
    assert "last_error=" not in message
    assert "metadata file" not in message
    assert str(runtime_paths.service_log_file(client.home)) in message
    assert error.evidence["startup_error_cause"] == _cause()
    assert error.evidence["last_probe_error"] == (
        "Unable to read the application runtime service metadata file"
    )


def test_startup_failure_without_startup_error_keeps_probe_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")
    attempt = runtime_client_module._StartupAttempt(last_error="probe failed")

    message = str(
        client._startup_failure(
            "application_runtime_startup_failed", attempt, cause=OSError("refused")
        )
    )

    assert "last_error=probe failed" in message
    assert "cause=OSError: refused." in message


def test_coordinated_failure_message_shows_the_recorded_root_cause(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")
    record = StartupRecord(
        runtime_key="shop",
        generation="generation-a",
        owner=StartupOwnerIdentity(id="owner", pid=123, process_started_at=1.0),
        created_at=1.0,
        updated_at=1.0,
        state=StartupState.FAILED,
        failure={
            "code": "application_runtime_startup_failed",
            "message": "Application source file failed to execute: /app.py: RuntimeError: boom",
            "cause": _cause(),
        },
    )

    message = str(client._coordinated_failure(record, started_at=time.monotonic()))

    assert "terminal_startup_cause=Application source file failed to execute" in message
    assert "cause=RuntimeError: boom." in message
