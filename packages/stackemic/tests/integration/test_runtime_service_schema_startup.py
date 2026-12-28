"""A verify-mode start through the persistent application runtime service.

The service builds the readiness attestation before the ASGI lifespan runs the schema policy,
so it must reach the same verdict as an in-process start and must not create storage.
"""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from stackemic import BaseModel, SchemaManagementConfig, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.runtime.application_service import app_registry
from stackemic.runtime.application_service import paths as runtime_paths
from stackemic.runtime.application_service import service as service_module
from stackemic.runtime.application_service.service import main as service_main
from stackemic.schema import Mapped, String, mapped_column

from tools.test_runtime_isolation import use_account_runtime_root

from ._schema_instance import write_notes_revision

pytestmark = [
    pytest.mark.integration,
    pytest.mark.migration_lifecycle,
    pytest.mark.skipif(os.name == "nt", reason="POSIX ownership and modes"),
]

APP_NAME = "verify-service"

ServiceNote = type(
    "ServiceNote",
    (BaseModel,),
    {
        "__tablename__": "service_notes",
        "__annotations__": {"title": Mapped[str]},
        "title": mapped_column(String(120), nullable=False),
    },
)
ServiceNotes = Stack(ServiceNote)


@pytest.fixture()
def start_service(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Return a function that starts the runtime service of a verify-mode application."""

    use_account_runtime_root(monkeypatch, tmp_path / "account")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(service_module, "_redirect_output_to_log", lambda _path: None)
    # The installed-distribution identity is not the subject of these tests.
    monkeypatch.setattr(
        service_module,
        "application_runtime_identity",
        lambda name: {"app_name": name, "artifact_identity": "verify-service-artifact"},
    )
    project_root = tmp_path / "project"
    write_notes_revision(project_root)
    applications: list[Stackemic] = []

    def start(database: Path) -> dict[str, Any]:
        application = Stackemic(
            APP_NAME,
            stacks=[ServiceNotes],
            database=SQLite(str(database)),
            mode="prod",
            schema_management=SchemaManagementConfig(mode="verify"),
            project_root=project_root,
        )
        applications.append(application)
        monkeypatch.setattr(app_registry, "resolve_app", lambda _name: application)
        attempt = str(uuid.uuid4())
        assert service_main(["--app", APP_NAME, "--startup-attempt", attempt]) == 1
        error_file = runtime_paths.startup_error_file(runtime_paths.runtime_home(APP_NAME))
        return json.loads(error_file.read_text(encoding="utf-8"))

    yield start
    for application in applications:
        application.database_runtime.engine.dispose()


@pytest.mark.parametrize("relative", ["app.db", "absent/app.db"])
def test_service_start_of_a_missing_database_fails_with_database_missing(
    start_service, tmp_path: Path, relative: str
) -> None:
    (tmp_path / "data").mkdir()
    database = tmp_path / "data" / relative

    error = start_service(database)

    assert "Reason: database_missing" in error["message"]
    assert "schema_not_ready" not in error["message"]
    assert not database.exists()
    assert database.parent.exists() is (database.parent == tmp_path / "data")


def test_service_start_of_a_database_behind_the_heads_fails_with_schema_not_ready(
    start_service, tmp_path: Path
) -> None:
    database = tmp_path / "app.db"
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("CREATE TABLE unrelated (id INTEGER)")
    before = database.read_bytes()

    error = start_service(database)

    assert "schema_not_ready" in error["message"]
    assert "stackemic migrate upgrade --app" in error["message"]
    assert database.read_bytes() == before
