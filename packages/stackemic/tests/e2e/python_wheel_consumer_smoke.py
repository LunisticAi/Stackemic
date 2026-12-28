from __future__ import annotations

import importlib
import json
import tempfile
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.adapters.webmcp import WebMCPAdapter
from stackemic.databases.migrations import database_engine, migration_connection, upgrade_database
from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key
from stackemic.runtime.services.schema_management.target import migration_target
from stackemic.tooling.migrations import upgrade_application_database
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
from stackemic.tooling.testing.helpers import testing_database_for


class Item(BaseModel):
    __tablename__ = "items"
    __route__ = "items"
    id: int

    @GET("")
    def list(self) -> list[dict[str, int]]:
        return [{"id": 1}]


def _assert_framework_revisions_ship() -> None:
    """The Alembic environment and the framework revisions are packaged: an upgrade runs."""

    with tempfile.TemporaryDirectory() as scratch:
        database = Path(scratch) / "wheel-consumer.sqlite3"
        app = SimpleNamespace(
            name="wheel-consumer",
            project_root=Path(scratch),
            database_url=f"sqlite:///{database}",
            _stacks=[],
            _plugin_manager=None,
            merged_applications=(),
        )
        engine = database_engine(database)
        try:
            with migration_connection(engine) as connection:
                result = upgrade_database(migration_target(app), connection, app=app)
        finally:
            engine.dispose()
    assert result.after.is_current, result.after.to_dict()
    assert set(result.after.recorded) >= {"hotswap_0001", "jobs_0002", "mesh_0006"}


def run() -> None:
    source_version = version("stackemic")
    expected_versions = {
        "stackemic": source_version,
        "stackemic-core": source_version,
        "stackemic-audit": source_version,
        "stackemic-events": source_version,
        "stackemic-logging": source_version,
        "stackemic-middleware": source_version,
        "stackemic-ratelimit": source_version,
        "stackemic-soft-delete": source_version,
        "stackemic-timestamps": source_version,
        "stackemic-commands": source_version,
        "stackemic-files": source_version,
        "stackemic-git": source_version,
        "stackemic-projects": source_version,
        "stackemic-webmcp": source_version,
    }
    assert {name: version(name) for name in expected_versions} == expected_versions
    assert importlib.util.find_spec("stackemic.plugins.default") is None
    assert importlib.util.find_spec("stackemic.plugins.extra") is None

    assert WebMCPAdapter.__module__ == "stackemic.adapters.webmcp.adapter"
    assert upgrade_application_database.__module__ == "stackemic.tooling.migrations.upgrade"
    _assert_framework_revisions_ship()
    assert callable(importlib.import_module("stackemic.migrations").stackemic_options)
    for removed_module in (
        "stackemic.tooling.migrations.alembic",
        "stackemic.tooling.migrations.lifecycle",
        "stackemic.databases.sqlite_rebuild",
    ):
        try:
            importlib.import_module(removed_module)
        except ModuleNotFoundError:
            pass
        else:
            raise AssertionError(f"removed migration module was packaged: {removed_module}")
    app_root = Path.cwd().resolve()
    runtime = Stackemic(
        "wheel-consumer",
        stacks=[Stack(Item)],
        prefix="/api",
        policy_defaults={"auth": {"enabled": False}},
        auth_policy=lambda spec, request, config: None,
        database=testing_database_for([Item]),
        project_root=app_root,
        runtime_origin="http://127.0.0.1:8000",
        adapters=[StarletteAdapter(), WebMCPAdapter()],
        runtime_tools="dev",
    )
    discovered_default_plugins = {
        type(plugin).__name__
        for plugin in runtime.plugins
        if type(plugin).__module__.startswith("stackemic.plugins.")
    }
    assert {
        "Audit",
        "Events",
        "Logging",
        "Middleware",
        "RateLimit",
        "SoftDelete",
        "Timestamps",
    } <= discovered_default_plugins
    runtime.webmcp.surface("public", endpoints=["Item.list"])
    with TestClient(runtime.app):
        pass
    assert runtime.runtime_project_ref is not None
    artifacts_path = (
        get_project_cache_dir_by_key(runtime.runtime_project_ref.key) / "stackemic.artifacts.json"
    )
    artifacts = json.loads(artifacts_path.read_text(encoding="utf-8"))
    tools = artifacts["client_surfaces"]["webmcp"]["surfaces"]["public"]["tools"]
    assert [tool["name"] for tool in tools] == ["Item.list"]
    assert tools[0]["endpoint_id"] in artifacts["endpoints"]

    client = TestClient(runtime.app)
    response = client.get("/api/items")
    assert response.status_code == 200, response.text
    assert response.json() == [{"id": 1}], response.json()


if __name__ == "__main__":
    run()
