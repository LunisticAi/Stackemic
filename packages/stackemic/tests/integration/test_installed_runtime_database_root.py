from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest
from stackemic.runtime.application_service import ApplicationRuntimeClient
from stackemic.runtime.application_service.file_exports import APPLICATION_EXPORT_VALUE
from stackemic.tooling.testing.helpers import LifespanTestClient


def _install_project_database_fixture(
    tmp_path: Path,
) -> tuple[Path, dict[str, str], str]:
    project_root = tmp_path / "project"
    project_root.mkdir()
    app_name = (
        "database-root-fixture-" + hashlib.sha256(str(tmp_path).encode("utf-8")).hexdigest()[:12]
    )
    source_root = tmp_path / "source"
    source_root.mkdir()
    module = source_root / "app.py"
    module.write_text(
        """
import os
from pathlib import Path

from stackemic import BaseModel, SchemaManagementConfig, Stack, Stackemic
from stackemic.databases import SQLite


class Record(BaseModel):
    __tablename__ = "installed_runtime_records"
    value: str


class Records(Stack(Record)):
    pass


def create_app():
    schema_mode = os.environ["STACKEMIC_TEST_SCHEMA_MODE"]
    return Stackemic(
        os.environ["STACKEMIC_TEST_APP_NAME"],
        stacks=[Records],
        database=SQLite("data/runtime.sqlite3"),
        mode="prod" if schema_mode == "verify" else "dev",
        schema_management=SchemaManagementConfig(mode=schema_mode),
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
""".lstrip(),
        encoding="utf-8",
    )
    dist_info = tmp_path / "stackemic_database_root_fixture-1.0.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: stackemic-database-root-fixture\nVersion: 1.0\n",
        encoding="utf-8",
    )
    (dist_info / "entry_points.txt").write_text(
        f"[stackemic.apps]\n{app_name} = {APPLICATION_EXPORT_VALUE}\n",
        encoding="utf-8",
    )
    (dist_info / "direct_url.json").write_text(
        json.dumps({"dir_info": {"editable": True}, "url": source_root.as_uri()}),
        encoding="utf-8",
    )
    existing_pythonpath = os.environ.get("PYTHONPATH", "")
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(tmp_path), existing_pythonpath) if part
    )
    env["STACKEMIC_TEST_APP_NAME"] = app_name
    env["STACKEMIC_TEST_PROJECT_ROOT"] = str(project_root)
    env["STACKEMIC_TEST_SCHEMA_MODE"] = "bootstrap"
    return project_root, env, app_name


def _wait_stopped(client: ApplicationRuntimeClient) -> None:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if not (client.home / "service.json").exists():
            return
        time.sleep(0.05)
    raise AssertionError("application runtime did not stop")


@pytest.mark.integration
def test_installed_runtime_resolves_relative_sqlite_path_from_project_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_root, env, app_name = _install_project_database_fixture(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)

    spec = importlib.util.spec_from_file_location(
        "installed_database_root_fixture_app", tmp_path / "source/app.py"
    )
    assert spec is not None and spec.loader is not None
    fixture = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture)
    development = fixture.create_app()
    database = project_root / "data/runtime.sqlite3"
    with LifespanTestClient(development.app):
        session = development.database_runtime.session_local()
        try:
            session.add(fixture.Record(id="record-1", value="preserved"))
            session.commit()
        finally:
            session.close()
    development.database_runtime.engine.dispose()

    client = ApplicationRuntimeClient(app_name=app_name, workspace=tmp_path)
    try:
        assert client.ensure_running()["status"] == "ready"
        assert not (client.home / "data/runtime.sqlite3").exists()
        with closing(sqlite3.connect(database)) as connection, connection:
            assert connection.execute("SELECT value FROM installed_runtime_records").fetchall() == [
                ("preserved",)
            ]
    finally:
        if (client.home / "service.json").exists():
            client.shutdown()
            _wait_stopped(client)
        shutil.rmtree(client.home, ignore_errors=True)
