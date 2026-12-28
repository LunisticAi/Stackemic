"""stackemic migrate upgrade stops a running runtime itself, and no client starts it during the upgrade."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from stackemic.runtime.application_service import (
    ApplicationRuntimeClient,
    stop_application_runtime,
)
from stackemic.runtime.application_service import upgrade as runtime_upgrade
from stackemic.runtime.application_service.file_exports import APPLICATION_EXPORT_VALUE
from stackemic.tooling.migrations import upgrade as migration_upgrade
from stackemic.tooling.testing import isolated_application_runtime

pytestmark = [pytest.mark.integration, pytest.mark.migration_lifecycle]

_APP_SOURCE = """
import os
from pathlib import Path

from stackemic import BaseModel, SchemaManagementConfig, Stack, Stackemic
from stackemic.databases import SQLite


class Note(BaseModel):
    __tablename__ = "race_notes"
    title: str


class Notes(Stack(Note)):
    pass


def create_app():
    return Stackemic(
        os.environ["STACKEMIC_TEST_APP_NAME"],
        stacks=[Notes],
        database=SQLite("data/runtime.sqlite3"),
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        project_root=Path(os.environ["STACKEMIC_TEST_PROJECT_ROOT"]),
    )


def __getattr__(name):
    if name != "api":
        raise AttributeError(f"module has no attribute {name!r}")
    global api
    try:
        return api
    except NameError:
        api = create_app()
        return api
"""

_SUPERVISOR = object()


def _install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, Any]:
    project_root = tmp_path / "project"
    project_root.mkdir()
    app_name = "migrate-race-" + hashlib.sha256(str(tmp_path).encode("utf-8")).hexdigest()[:12]
    source_root = tmp_path / "source"
    source_root.mkdir()
    (source_root / "app.py").write_text(_APP_SOURCE.lstrip(), encoding="utf-8")
    dist_info = tmp_path / "stackemic_migrate_race_fixture-1.0.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: stackemic-migrate-race-fixture\nVersion: 1.0\n",
        encoding="utf-8",
    )
    (dist_info / "entry_points.txt").write_text(
        f"[stackemic.apps]\n{app_name} = {APPLICATION_EXPORT_VALUE}\n", encoding="utf-8"
    )
    (dist_info / "direct_url.json").write_text(
        json.dumps({"dir_info": {"editable": True}, "url": source_root.as_uri()}),
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    pythonpath = os.environ.get("PYTHONPATH", "")
    monkeypatch.setenv(
        "PYTHONPATH", os.pathsep.join(part for part in (str(tmp_path), pythonpath) if part)
    )
    monkeypatch.setenv("STACKEMIC_TEST_APP_NAME", app_name)
    monkeypatch.setenv("STACKEMIC_TEST_PROJECT_ROOT", str(project_root))
    spec = importlib.util.spec_from_file_location(
        "migrate_race_fixture_app", source_root / "app.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return app_name, module.create_app()


def test_migrate_upgrade_stops_a_supervised_runtime_that_clients_keep_starting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_name, instance = _install(tmp_path, monkeypatch)
    start_requests: list[float] = []

    # The supervisor double records each start request and starts the runtime as
    # systemctl --user start would.
    def supervisor_registration(self: ApplicationRuntimeClient, attempt: Any) -> object:
        return _SUPERVISOR

    def request_supervised_start(
        self: ApplicationRuntimeClient, registration: object, attempt: Any
    ) -> None:
        assert registration is _SUPERVISOR
        start_requests.append(time.monotonic())
        attempt.spawned_process = self._spawn_service(attempt.startup_attempt_id)

    monkeypatch.setattr(
        ApplicationRuntimeClient, "_supervisor_registration", supervisor_registration
    )
    monkeypatch.setattr(
        ApplicationRuntimeClient, "_request_supervised_start", request_supervised_start
    )

    window: dict[str, float] = {}
    real_stop = runtime_upgrade._stop_application_runtime_coordinated
    real_upgrade = migration_upgrade.upgrade_database

    def recording_stop(*args: Any, **kwargs: Any) -> dict[str, Any]:
        window["stop"] = time.monotonic()
        return real_stop(*args, **kwargs)

    def slow_upgrade(*args: Any, **kwargs: Any) -> Any:
        # A long migration gives the connected clients time to try a start.
        time.sleep(1.0)
        result = real_upgrade(*args, **kwargs)
        window["end"] = time.monotonic()
        return result

    monkeypatch.setattr(runtime_upgrade, "_stop_application_runtime_coordinated", recording_stop)
    monkeypatch.setattr(migration_upgrade, "upgrade_database", slow_upgrade)

    with isolated_application_runtime(tmp_path / "runtimes"):
        client = ApplicationRuntimeClient(
            app_name=app_name, workspace=tmp_path, startup_timeout_seconds=60.0
        )
        assert client.ensure_running()["status"] == "ready"
        stop_loop = threading.Event()
        errors: list[str] = []

        def connected_client() -> None:
            bridge = ApplicationRuntimeClient(
                app_name=app_name, workspace=tmp_path, startup_timeout_seconds=60.0
            )
            while not stop_loop.is_set():
                try:
                    bridge.ensure_running()
                except Exception as exc:  # recorded and asserted below
                    errors.append(f"{type(exc).__name__}: {exc}")
                time.sleep(0.02)

        loop = threading.Thread(target=connected_client, daemon=True)
        loop.start()
        try:
            receipt = migration_upgrade.upgrade_application_database(
                instance, lock_timeout=10.0, backup_directory=tmp_path / "backups"
            )
            deadline = time.monotonic() + 60.0
            while not any(moment > window["end"] for moment in start_requests):
                assert time.monotonic() < deadline, "no client started the runtime again"
                time.sleep(0.05)
            ready = client.ensure_running()
        finally:
            stop_loop.set()
            loop.join(timeout=90.0)
            stop_application_runtime(app_name, timeout_seconds=30.0, client=client)

    assert receipt["stop"]["outcome"] == "stopped"
    # The running application was at its heads, so the upgrade had nothing to back up.
    assert (receipt["outcome"], receipt["backup"]) == ("noop", None)
    assert [moment for moment in start_requests if window["stop"] <= moment <= window["end"]] == []
    assert ready["status"] == "ready"
    assert errors == []
