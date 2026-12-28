from __future__ import annotations

import asyncio
import inspect
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from stackemic.runtime.application_service import (
    RuntimeStatus,
    disable_application_runtime,
    enable_application_runtime,
    stop_application_runtime,
)
from stackemic.runtime.application_service.paths import (
    checkout_runtime_profile,
    runtime_profile,
)
from stackemic.runtime.codegen.catalog.runtime_registry import register_runtime_instance
from stackemic.tooling import trust as trust_store
from stackemic_mcp.app import create_app
from stackemic_mcp.integrations.runtime_control import (
    RuntimeAppDisabled,
    RuntimeAppNotLaunchable,
    RuntimeAppUnknown,
    RuntimeControlDisabled,
    RuntimeControlService,
    RuntimeUnavailable,
    _start_workspace_runtime,
    redact,
)
from stackemic_mcp.runtime import build_runtime_context


class FakeClient:
    def __init__(self, app_name: str, observations: list[object] | None = None) -> None:
        self.app_name = app_name
        self.observations = iter(observations or [])
        self.calls: list[tuple[str, object]] = []

    def observe(self, *, timeout_seconds: float) -> object:
        self.calls.append(("observe", timeout_seconds))
        return next(self.observations)

    def ensure_running(self) -> dict[str, object]:
        self.calls.append(("ensure_running", None))
        return {"status": "ready", "runtime_id": "new-generation", "token": "secret"}


def _service(
    tmp_path: Path,
    *,
    apps: dict[str, str] | None = None,
    instances: list[dict[str, object]] | None = None,
    client: FakeClient | None = None,
    enabled: bool = True,
    stop_runtime: object | None = None,
    workspace_apps: list[dict[str, object]] | None = None,
    workspace_start: object | None = None,
) -> RuntimeControlService:
    return RuntimeControlService(
        enable_control=enabled,
        list_apps=lambda: {"demo": "demo:app"} if apps is None else apps,
        list_instances=lambda: instances or [],
        client_factory=lambda name: client or FakeClient(name),
        stop_runtime=stop_runtime or stop_application_runtime,
        runtime_home_factory=lambda name: tmp_path / name,
        list_workspace_apps=lambda: workspace_apps or [],
        workspace_start=workspace_start,
    )


def test_runtime_control_is_off_by_default() -> None:
    for entry_point in (create_app, build_runtime_context):
        parameter = inspect.signature(entry_point).parameters["enable_runtime_control"]
        assert parameter.default is False


def test_start_refuses_an_untrusted_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trust_store.untrust(tmp_path)
    monkeypatch.setattr(
        "stackemic_mcp.integrations.runtime_control.subprocess.run",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("project code ran")),
    )

    with pytest.raises(
        RuntimeControlDisabled,
        match=re.escape(f"project {tmp_path.resolve()} is not trusted"),
    ):
        _start_workspace_runtime(
            {
                "app_name": "workspace",
                "entry_point": "workspace:create_app",
                "project_id": "project-workspace",
                "project_root": str(tmp_path),
            }
        )


def test_control_disabled_and_unknown_app_are_rejected(tmp_path: Path) -> None:
    disabled = _service(tmp_path, enabled=False)
    with pytest.raises(RuntimeControlDisabled, match="disabled"):
        disabled.start("demo")
    with pytest.raises(RuntimeAppUnknown, match="not known"):
        _service(tmp_path).start("missing")


def test_apps_merge_installed_workspace_and_cached_discovery(tmp_path: Path) -> None:
    service = _service(
        tmp_path,
        apps={"installed": "installed:create_app"},
        workspace_apps=[
            {
                "app_name": "workspace",
                "entry_point": "workspace:create_app",
                "project_id": "project-workspace",
                "project_root": str(tmp_path),
            }
        ],
        instances=[{"app_name": "cached", "project_key": "cached"}],
    )

    assert service.apps() == {
        "control_enabled": True,
        "installed": ["installed"],
        "known": ["cached", "installed", "workspace"],
        "launchable": ["installed", "workspace"],
        "workspace": ["workspace"],
    }


def test_cached_app_status_and_stop_do_not_require_local_install(tmp_path: Path) -> None:
    observation = SimpleNamespace(
        status=RuntimeStatus.ABSENT,
        readiness=None,
        runtime_id=None,
        pid=None,
        process_started_at=None,
        lock_held=False,
        lock_owner_pid=None,
        endpoint_available=False,
        last_error=None,
    )
    client = FakeClient("cached", [observation])
    stopped: list[object] = []

    def stop(app_name: str, *, timeout_seconds: float, client: object) -> dict[str, object]:
        stopped.append((app_name, timeout_seconds, client))
        return {"application": app_name, "status": "stopped"}

    service = _service(
        tmp_path,
        apps={},
        instances=[{"app_name": "cached", "project_key": "cached"}],
        client=client,
        stop_runtime=stop,
    )

    assert service.status("cached")["status"] == "absent"
    assert service.stop("cached", timeout_seconds=2)["status"] == "stopped"
    assert stopped == [("cached", 2, client)]


def test_default_runtime_registry_reads_the_user_runtime_registry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A project-local artifact cache does not hide the runtime from runtime control.
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "project" / ".cache"))
    monkeypatch.setenv("STACKEMIC_RUNTIME_REGISTRY_DIR", str(tmp_path / "registry"))
    register_runtime_instance(
        project_key="cached-project",
        app_name="cached",
        project_root=str(tmp_path / "project"),
        origin="http://127.0.0.1:8123",
        pid=123,
    )
    client = FakeClient(
        "cached",
        [
            SimpleNamespace(
                status=RuntimeStatus.ABSENT,
                readiness=None,
                runtime_id=None,
                pid=None,
                process_started_at=None,
                lock_held=False,
                lock_owner_pid=None,
                endpoint_available=False,
                last_error=None,
            )
        ],
    )
    service = RuntimeControlService(
        list_apps=lambda: {},
        observer_factory=lambda _name: client,
        runtime_home_factory=lambda name: tmp_path / name,
    )

    assert service.apps()["known"] == ["cached"]
    assert service.status("cached")["status"] == "absent"


def test_workspace_app_starts_through_trusted_project_launcher(tmp_path: Path) -> None:
    descriptor = {
        "app_name": "workspace",
        "entry_point": "workspace:create_app",
        "project_id": "project-workspace",
        "project_root": str(tmp_path),
    }
    launches: list[dict[str, object]] = []

    service = _service(
        tmp_path,
        apps={},
        workspace_apps=[descriptor],
        workspace_start=lambda app: (
            launches.append(app)
            or {
                "application": "workspace",
                "status": "ready",
                "runtime_id": "runtime-workspace",
            }
        ),
    )

    assert service.start("workspace")["runtime_id"] == "runtime-workspace"
    assert launches == [descriptor]


def test_workspace_app_name_collision_is_not_launchable(tmp_path: Path) -> None:
    workspace_apps = [
        {
            "app_name": "duplicate",
            "entry_point": "first:create_app",
            "project_id": "first",
            "project_root": str(tmp_path / "first"),
        },
        {
            "app_name": "duplicate",
            "entry_point": "second:create_app",
            "project_id": "second",
            "project_root": str(tmp_path / "second"),
        },
    ]

    with pytest.raises(RuntimeAppNotLaunchable, match="more than one"):
        _service(tmp_path, apps={}, workspace_apps=workspace_apps).start("duplicate")


def test_installed_and_workspace_app_name_collision_is_not_launchable(tmp_path: Path) -> None:
    workspace_app = {
        "app_name": "duplicate",
        "entry_point": "workspace:create_app",
        "project_id": "workspace",
        "project_root": str(tmp_path),
    }
    service = _service(
        tmp_path,
        apps={"duplicate": "installed:create_app"},
        workspace_apps=[workspace_app],
    )

    assert service.apps()["launchable"] == []
    with pytest.raises(RuntimeAppNotLaunchable, match="both the MCP environment"):
        service.start("duplicate")


def test_runtime_failures_are_reported_as_unavailable(tmp_path: Path) -> None:
    class BrokenClient(FakeClient):
        def observe(self, *, timeout_seconds: float) -> object:
            raise RuntimeError("endpoint failed")

    service = _service(tmp_path, client=BrokenClient("demo"))

    with pytest.raises(RuntimeUnavailable, match="endpoint failed"):
        service.status("demo")


@pytest.mark.parametrize("timeout", [0, -1, float("inf"), float("nan"), True])
def test_stop_rejects_invalid_timeout_as_input_error(tmp_path: Path, timeout: float) -> None:
    with pytest.raises(ValueError, match="finite and positive"):
        _service(tmp_path).stop("demo", timeout_seconds=timeout)


def test_workspace_launcher_uses_project_virtual_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    python = tmp_path / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    python.parent.mkdir(parents=True)
    python.write_text("", encoding="utf-8")
    python.chmod(0o700)
    calls: list[tuple[list[str], dict[str, object]]] = []

    def run(command: list[str], **kwargs: object) -> object:
        calls.append((command, kwargs))
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                {
                    "application": "workspace",
                    "format_version": 1,
                    "operation": "runtime.start",
                    "outcome": "started",
                    "runtime_id": "runtime-workspace",
                    "status": "ready",
                }
            ),
            stderr="",
        )

    monkeypatch.setattr(
        "stackemic_mcp.integrations.runtime_control.subprocess.run",
        run,
    )

    result = _start_workspace_runtime(
        {
            "app_name": "workspace",
            "entry_point": "workspace:create_app",
            "project_id": "project-workspace",
            "project_root": str(tmp_path),
        }
    )

    assert result["runtime_id"] == "runtime-workspace"
    assert calls[0][0] == [
        str(python),
        "-m",
        "stackemic.tooling.cli",
        "runtime",
        "start",
        "workspace",
    ]
    assert calls[0][1]["cwd"] == tmp_path.resolve()


def test_workspace_launcher_uses_uv_without_sync_when_project_has_no_venv(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uv = tmp_path / "uv"
    uv.write_text("", encoding="utf-8")
    uv.chmod(0o700)
    commands: list[list[str]] = []
    monkeypatch.setattr(
        "stackemic_mcp.integrations.runtime_control.shutil.which",
        lambda name: str(uv) if name == "uv" else None,
    )
    monkeypatch.setattr(
        "stackemic_mcp.integrations.runtime_control.subprocess.run",
        lambda command, **_kwargs: (
            commands.append(command),
            SimpleNamespace(
                returncode=0,
                stdout=json.dumps(
                    {
                        "application": "workspace",
                        "outcome": "started",
                        "status": "ready",
                    }
                ),
                stderr="",
            ),
        )[1],
    )

    _start_workspace_runtime(
        {
            "app_name": "workspace",
            "entry_point": "workspace:create_app",
            "project_id": "project-workspace",
            "project_root": str(tmp_path),
        }
    )

    assert commands[0][:8] == [
        str(uv.resolve()),
        "run",
        "--no-sync",
        "--project",
        str(tmp_path.resolve()),
        "python",
        "-m",
        "stackemic.tooling.cli",
    ]


def test_status_observes_without_autostart(tmp_path: Path) -> None:
    client = FakeClient(
        "demo",
        [
            SimpleNamespace(
                status=RuntimeStatus.ACTIVE,
                readiness={"status": "ready", "runtime_id": "run-1", "token": "hidden"},
                runtime_id="run-1",
                pid=42,
                process_started_at=12.5,
                lock_held=True,
                lock_owner_pid=42,
                endpoint_available=True,
                last_error=None,
            )
        ],
    )
    result = _service(tmp_path, client=client).status("demo")
    assert result["status"] == "active"
    assert result["runtime_id"] == "run-1"
    assert result["pid"] == 42
    assert result["readiness"] == {"status": "ready", "runtime_id": "run-1"}


def test_status_and_logs_redact_common_secret_forms(tmp_path: Path) -> None:
    assert "hidden" not in redact("api_key=hidden access_token: hidden client-secret=hidden")
    assert "Basic hidden" not in redact("Authorization: Basic hidden")
    assert "hidden" not in redact('{"token": "hidden", "client_secret": "hidden"}')

    client = FakeClient(
        "demo",
        [
            SimpleNamespace(
                status=RuntimeStatus.ACTIVE,
                readiness={
                    "status": "ready",
                    "api_key": "hidden",
                    "nested": {"client_secret": "hidden"},
                },
                runtime_id="run-1",
                pid=42,
                process_started_at=12.5,
                lock_held=True,
                lock_owner_pid=42,
                endpoint_available=True,
                last_error="access_token=hidden",
            )
        ],
    )

    result = _service(tmp_path, client=client).status("demo")

    assert result["readiness"] == {"status": "ready", "nested": {}}
    assert result["last_error"] == "[REDACTED]"
    assert "token" not in json.dumps(result)
    assert [call[0] for call in client.calls] == ["observe"]


def test_start_uses_singleton_and_stop_restart_pin_generation(tmp_path: Path) -> None:
    client = FakeClient("demo")
    stopped: list[tuple[str, float, object]] = []

    def stop(app_name: str, *, timeout_seconds: float, client: object) -> dict[str, object]:
        stopped.append((app_name, timeout_seconds, client))
        return {"status": "stopped", "runtime_id": "old-generation"}

    service = _service(tmp_path, client=client, stop_runtime=stop)
    assert service.start("demo")["runtime_id"] == "new-generation"
    service.stop("demo", timeout_seconds=3)
    service.restart("demo", timeout_seconds=4)
    assert client.calls[0][0] == "ensure_running"
    assert [(item[0], item[1]) for item in stopped] == [("demo", 3), ("demo", 4)]
    assert all(item[2] is client for item in stopped)


def test_start_and_restart_refuse_a_disabled_app_and_status_shows_it(tmp_path: Path) -> None:
    client = FakeClient("demo", [SimpleNamespace(status=RuntimeStatus.ABSENT)] * 2)
    service = _service(
        tmp_path, client=client, stop_runtime=lambda *_args, **_kwargs: pytest.fail("it stopped")
    )
    assert service.status("demo")["disabled"] is None
    disable_application_runtime("demo", timeout_seconds=5.0, reason="memory bug")

    for operation in (service.start, service.restart):
        with pytest.raises(RuntimeAppDisabled, match="memory bug") as raised:
            operation("demo")
        assert raised.value.code == "application_runtime_disabled"
        assert "stackemic runtime enable demo" in str(raised.value)

    assert service.status("demo")["disabled"]["reason"] == "memory bug"
    assert [call[0] for call in client.calls] == ["observe", "observe"]
    enable_application_runtime("demo")
    assert service.start("demo")["runtime_id"] == "new-generation"


def test_the_developer_server_has_no_tool_that_enables_an_app(tmp_path: Path) -> None:
    assert not [name for name in _tools(tmp_path, control=True) if "enable" in name]


def test_instances_are_deduped_and_secret_fields_are_removed(tmp_path: Path) -> None:
    service = _service(
        tmp_path,
        instances=[
            {
                "instance_id": "p:1",
                "app_name": "demo",
                "pid": 1,
                "db_url": "sqlite://secret",
                "token": "x",
            },
            {
                "instance_id": "p:1",
                "app_name": "demo",
                "origin": "http://127.0.0.1:1",
            },
        ],
    )
    result = service.instances(page=1, per_page=1)
    assert result["pagination"]["total"] == 1
    assert len(result["items"]) == 1
    assert "db_url" not in result["items"][0]
    assert "token" not in result["items"][0]
    assert "origin" not in result["items"][0]


def test_instances_are_bounded_filtered_and_deduped_by_runtime_identity(tmp_path: Path) -> None:
    project_root = tmp_path / "workspace" / "demo"
    project_root.mkdir(parents=True)
    service = _service(
        tmp_path,
        instances=[
            {
                "instance_id": "demo:1",
                "project_key": "demo",
                "project_root": str(project_root / ".." / "demo"),
                "app_name": "demo",
                "pid": os.getpid(),
                "last_seen_at": "2026-01-01T00:00:00+00:00",
            },
            {
                "instance_id": "demo:2",
                "project_key": "demo",
                "project_root": str(project_root),
                "app_name": "demo",
                "pid": os.getpid(),
                "last_seen_at": "2026-02-01T00:00:00+00:00",
            },
            {
                "instance_id": "other:3",
                "project_key": "other",
                "project_root": "/workspace/other",
                "app_name": "other",
                "pid": os.getpid(),
                "last_seen_at": "2026-03-01T00:00:00+00:00",
            },
        ],
    )

    result = service.instances(page=1, per_page=1, query="demo")

    assert result["pagination"]["total"] == 1
    assert result["items"][0]["instance_id"] == "demo:2"
    assert result["items"][0]["project_id"].startswith("project_")


def test_logs_are_structured_filtered_and_redacted(tmp_path: Path) -> None:
    home = tmp_path / "demo"
    home.mkdir()
    (home / "service.log").write_text(
        json.dumps(
            {
                "timestamp": "2026-08-26T10:00:00Z",
                "level": "INFO",
                "message": "started",
                "logger": "demo.worker",
                "request_id": "req-1",
                "runtime_generation": "gen-1",
                "project_id": "project-1",
            }
        )
        + "\n"
        + json.dumps(
            {
                "time": "2026-08-26T10:01:00Z",
                "level": "ERROR",
                "message": "password=hidden failed",
                "logger": "demo.worker",
                "request_id": "req-2",
            }
        )
        + "\nplain Authorization: Bearer abc\n"
        + json.dumps({"timestamp": "2026-08-26T10:02:00Z", "level": "INFO", "message": "done"})
        + "\n",
        encoding="utf-8",
    )
    (home / "service.log").chmod(0o600)
    service = _service(tmp_path)
    result = service.logs("demo", limit=2, level="INFO")
    assert [record["message"] for record in result["records"]] == ["started", "done"]
    assert result["records"][0]["request_id"] == "req-1"
    assert "lines" not in result and "text" not in result
    assert result["stream"]["has_more"] is False
    plain = service.logs("demo", limit=10)
    assert plain["records"][2]["timestamp"] is None
    assert plain["records"][2]["level"] == "UNKNOWN"
    assert plain["records"][2]["message"] == "plain [REDACTED]"
    assert plain["records"][2]["format"] == "text"
    assert plain["records"][2]["record_id"]

    errors = service.logs("demo", limit=10, query="failed", request_id="req-2")
    assert errors["records"][0]["message"] == "[REDACTED] failed"
    assert errors["records"][0]["level"] == "ERROR"


def test_logs_cursor_pins_snapshot_across_appends(tmp_path: Path) -> None:
    home = tmp_path / "demo"
    home.mkdir()
    log = home / "service.log"
    log.write_text("one\ntwo\nthree\n", encoding="utf-8")
    log.chmod(0o600)
    service = _service(tmp_path)

    first = service.logs("demo", limit=2)
    cursor = first["stream"]["next_cursor"]
    log.write_text("one\ntwo\nthree\nfour\n", encoding="utf-8")

    older = service.logs("demo", limit=2, cursor=cursor)
    assert [record["message"] for record in older["records"]] == ["one"]


def test_logs_reject_invalid_cursor_and_apply_time_identity_filters(tmp_path: Path) -> None:
    home = tmp_path / "demo"
    home.mkdir()
    (home / "service.log").write_text(
        "\n".join(
            json.dumps(
                {
                    "timestamp": f"2026-08-26T10:0{i}:00Z",
                    "level": "INFO",
                    "message": f"event-{i}",
                    "logger": "worker",
                    "request_id": "req-1",
                    "runtime_generation": "gen-1",
                    "project_id": "project-1",
                }
            )
            for i in range(3)
        )
        + "\n",
        encoding="utf-8",
    )
    (home / "service.log").chmod(0o600)
    service = _service(tmp_path)

    result = service.logs(
        "demo",
        limit=10,
        since="2026-08-26T10:01:00Z",
        until="2026-08-26T10:01:59Z",
        logger="worker",
        runtime_generation="gen-1",
        project_id="project-1",
    )
    assert [record["message"] for record in result["records"]] == ["event-1"]
    with pytest.raises(ValueError, match="cursor"):
        service.logs("demo", cursor="not-a-cursor")


def test_logs_cursor_rejects_truncated_snapshot(tmp_path: Path) -> None:
    home = tmp_path / "demo"
    home.mkdir()
    log = home / "service.log"
    log.write_text("one\ntwo\nthree\n", encoding="utf-8")
    log.chmod(0o600)
    service = _service(tmp_path)
    cursor = service.logs("demo", limit=2)["stream"]["next_cursor"]
    log.write_text("one\n", encoding="utf-8")

    with pytest.raises(ValueError, match="snapshot"):
        service.logs("demo", limit=2, cursor=cursor)


def test_logs_paginate_without_append_and_reject_filter_mismatch(tmp_path: Path) -> None:
    home = tmp_path / "demo"
    home.mkdir()
    (home / "service.log").write_text(
        "\n".join(f"event-{i}" for i in range(5)) + "\n", encoding="utf-8"
    )
    (home / "service.log").chmod(0o600)
    service = _service(tmp_path)

    page = service.logs("demo", limit=2)
    assert [item["message"] for item in page["records"]] == ["event-3", "event-4"]
    page = service.logs("demo", limit=2, cursor=page["stream"]["next_cursor"])
    assert [item["message"] for item in page["records"]] == ["event-1", "event-2"]
    page = service.logs("demo", limit=2, cursor=page["stream"]["next_cursor"])
    assert [item["message"] for item in page["records"]] == ["event-0"]
    assert page["stream"]["next_cursor"] is None
    with pytest.raises(ValueError, match="filters"):
        service.logs(
            "demo",
            limit=2,
            cursor=service.logs("demo", limit=1)["stream"]["next_cursor"],
            query="event-0",
        )


def test_logs_normalize_naive_and_date_timestamps_and_bound_inputs(tmp_path: Path) -> None:
    home = tmp_path / "demo"
    home.mkdir()
    (home / "service.log").write_text(
        json.dumps({"timestamp": "2026-08-26", "message": "date"})
        + "\n"
        + json.dumps({"timestamp": "2026-08-26T12:00:00", "message": "naive"})
        + "\n",
        encoding="utf-8",
    )
    (home / "service.log").chmod(0o600)
    service = _service(tmp_path)
    result = service.logs("demo", limit=10, since="2026-08-26", until="2026-08-26T23:59:59Z")
    assert [item["timestamp"] for item in result["records"]] == [
        "2026-08-26T00:00:00+00:00",
        "2026-08-26T12:00:00+00:00",
    ]
    with pytest.raises(ValueError):
        service.logs("demo", limit=1, query="x" * 257)
    with pytest.raises(ValueError):
        service.logs("demo", limit=1, cursor=object())  # type: ignore[arg-type]


def test_logs_bound_scan_and_handle_invalid_utf8_non_objects_and_deep_json(tmp_path: Path) -> None:
    home = tmp_path / "demo"
    home.mkdir()
    deep = "[" * 2000 + "1" + "]" * 2000
    (home / "service.log").write_bytes((deep + "\n[]\n").encode() + b"bad\xff\n")
    (home / "service.log").chmod(0o600)
    service = _service(tmp_path)
    result = service.logs("demo", limit=10)
    assert len(result["records"]) == 3
    assert all(item["format"] == "text" for item in result["records"])
    assert result["stream"]["scanned_records"] <= 5000


def test_logs_report_byte_truncation_metadata(tmp_path: Path) -> None:
    home = tmp_path / "demo"
    home.mkdir()
    (home / "service.log").write_text("x" * (256 * 1024) + "\nlast\n", encoding="utf-8")
    (home / "service.log").chmod(0o600)
    result = _service(tmp_path).logs("demo", limit=1)
    assert result["records"][-1]["message"] == "last"
    assert result["stream"]["snapshot"]["truncated"] is True
    assert result["records"][-1]["record_id"]


def test_logs_reject_symbolic_links(tmp_path: Path) -> None:
    outside = tmp_path / "outside.log"
    outside.write_text("token=hidden\n", encoding="utf-8")
    home = tmp_path / "demo"
    home.mkdir()
    try:
        (home / "service.log").symlink_to(outside)
    except OSError as exc:
        pytest.skip(f"Symbolic links are unavailable: {exc}")

    with pytest.raises(RuntimeUnavailable, match="symbolic link"):
        _service(tmp_path).logs("demo")


def test_runtime_stack_maps_untyped_runtime_failures_to_unavailable() -> None:
    from stackemic_mcp.domains.runtime.stack import _call

    def fail() -> None:
        raise RuntimeError("runtime transport failed")

    with pytest.raises(RuntimeUnavailable, match="runtime transport failed"):
        _call(fail)


def test_missing_log_and_debug_startup_error_are_safe(tmp_path: Path) -> None:
    service = _service(tmp_path)
    missing = service.logs("demo")
    assert missing["missing"] is True
    assert missing["records"] == []
    assert missing["stream"] == {
        "has_more": False,
        "next_cursor": None,
        "snapshot": None,
        "schema": "runtime-log.v1",
        "source": "service.log",
        "scanned_records": 0,
        "scan_truncated": False,
        "returned_records": 0,
    }
    home = tmp_path / "demo"
    home.mkdir()
    (home / "startup-error.json").write_text(
        json.dumps({"message": "token=hidden", "traceback": "db_url=secret"}), encoding="utf-8"
    )
    (home / "startup-error.json").chmod(0o600)
    result = service.debug("demo")
    assert result["startup_error"]["message"] == "[REDACTED]"
    assert "traceback" not in result["startup_error"]
    assert result["logs"]["missing"] is True
    assert result["status"]["status"] == "unavailable"
    assert "secret" not in json.dumps(result)


def test_debug_ignores_symbolic_link_startup_error(tmp_path: Path) -> None:
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"message": "token=hidden"}), encoding="utf-8")
    home = tmp_path / "demo"
    home.mkdir()
    try:
        (home / "startup-error.json").symlink_to(outside)
    except OSError as exc:
        pytest.skip(f"Symbolic links are unavailable: {exc}")

    result = _service(tmp_path).debug("demo")

    assert result["startup_error"] is None
    assert "hidden" not in json.dumps(result)


def test_runtime_stack_exposes_route_only_context_tools() -> None:
    from stackemic_mcp.domains.runtime.stack import Runtime

    names = {name for name in dir(Runtime) if not name.startswith("_")}
    assert {"apps", "instances", "status", "start", "stop", "restart", "logs", "debug"} <= names


@pytest.mark.parametrize("operation", ["status", "stop", "logs", "debug"])
def test_workspace_runtime_uses_the_profile_of_the_project_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    """``start`` runs the project's Python, so the other tools read the same runtime home."""
    monkeypatch.delenv("STACKEMIC_RUNTIME_PROFILE", raising=False)
    project = tmp_path / "shop"
    site = (
        project
        / ".venv"
        / ("Lib/site-packages" if os.name == "nt" else "lib/python3.14/site-packages")
    )
    metadata = site / "shop-1.0.dist-info"
    metadata.mkdir(parents=True)
    (metadata / "METADATA").write_text("Metadata-Version: 2.1\nName: shop\nVersion: 1.0\n")
    (metadata / "entry_points.txt").write_text("[stackemic.apps]\nshop = shop.app:api\n")
    (metadata / "direct_url.json").write_text(
        json.dumps({"url": project.as_uri(), "dir_info": {"editable": True}})
    )
    expected = checkout_runtime_profile(project.resolve())
    seen: list[str | None] = []

    class Observer(FakeClient):
        def observe(self, *, timeout_seconds: float) -> object:
            seen.append(runtime_profile("shop"))
            return SimpleNamespace(status=RuntimeStatus.ACTIVE)

    def stop(app_name: str, **_: object) -> dict[str, object]:
        seen.append(runtime_profile(app_name))
        return {"status": "stopped"}

    def home(app_name: str) -> Path:
        seen.append(runtime_profile(app_name))
        return tmp_path / "home"

    service = RuntimeControlService(
        enable_control=True,
        list_apps=lambda: {},
        list_instances=lambda: [],
        client_factory=Observer,
        stop_runtime=stop,
        runtime_home_factory=home,
        list_workspace_apps=lambda: [
            {
                "app_name": "shop",
                "entry_point": "shop.app:api",
                "project_id": "project-shop",
                "project_root": str(project),
            }
        ],
    )

    getattr(service, operation)("shop")

    assert seen and set(seen) == {expected}
    assert runtime_profile("shop") is None


def test_instances_leave_out_a_process_that_ended(tmp_path: Path) -> None:
    ended = subprocess.Popen([sys.executable, "-c", ""])
    ended.wait()
    service = _service(
        tmp_path,
        instances=[
            {"app_name": "crashed", "project_key": "crashed", "pid": ended.pid},
            {"app_name": "running", "project_key": "running", "pid": os.getpid()},
            # The newer record of the same application belongs to a process that ended.
            {
                "app_name": "running",
                "project_key": "running",
                "pid": ended.pid,
                "last_seen_at": "2999-01-01T00:00:00+00:00",
            },
        ],
    )

    result = service.instances()

    assert [item["app_name"] for item in result["items"]] == ["running"]
    assert result["pagination"]["total"] == 1


def test_the_trust_message_gives_a_command_that_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An installed server brings its own Python, and puts no ``stackemic`` command on the PATH."""
    project = tmp_path / "my project"
    project.mkdir()
    monkeypatch.setattr(trust_store, "is_trusted", lambda path: False)
    monkeypatch.setattr("stackemic_mcp.integrations.runtime_control.is_trusted", lambda path: False)
    monkeypatch.setattr("shutil.which", lambda name: None)

    with pytest.raises(RuntimeControlDisabled) as refused:
        _start_workspace_runtime({"app_name": "demo", "project_root": str(project)})

    command = shlex.join(
        [sys.executable, "-m", "stackemic.tooling.cli", "trust", "add", str(project.resolve())]
    )
    assert command in str(refused.value)


def _tools(tmp_path: Path, *, control: bool) -> dict[str, object]:
    app = create_app(tmp_path, enable_runtime_control=control)
    listed = asyncio.run(app.mcp.server("developer").list_tools())
    return {tool.name: tool for tool in listed}


CONTROL_TOOLS = {"runtime_start", "runtime_stop", "runtime_restart"}


def test_control_tools_exist_only_when_control_is_enabled(tmp_path: Path) -> None:
    observing = _tools(tmp_path, control=False)
    controlling = _tools(tmp_path, control=True)

    assert not CONTROL_TOOLS & observing.keys()
    assert controlling.keys() - observing.keys() == CONTROL_TOOLS


def test_each_tool_has_a_description_and_the_correct_read_only_hint(tmp_path: Path) -> None:
    for name, tool in _tools(tmp_path, control=True).items():
        assert len(tool.description or "") > 40, name
        read_only = bool(tool.annotations and tool.annotations.read_only_hint)
        assert read_only is (name not in CONTROL_TOOLS), name
