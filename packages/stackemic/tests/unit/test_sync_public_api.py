from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from typing import TypedDict

from stackemic import GET, POST, BaseModel, Stack, Stackemic, sync
from stackemic.databases.migrations import migration_connection, prepare_database
from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key
from stackemic.runtime.services.schema_management.target import migration_target
from stackemic.tooling.cli import main
from stackemic.tooling.testing.helpers import testing_database_for
from typing_extensions import NotRequired, Required


class SyncItem(Stack(BaseModel)):
    __tablename__ = "sync_items"

    @GET
    def get(self) -> dict[str, bool]:
        return {"ok": True}


class ModuleSyncThing(Stack(BaseModel)):
    __tablename__ = "sync_things"

    @GET
    def get(self) -> dict[str, bool]:
        return {"ok": True}


class PathConverterThing(Stack(BaseModel)):
    __tablename__ = "path_converter_things"

    @GET("models/{model_id:path}")
    def by_model_path(self, model_id: str) -> dict[str, str]:
        return {"model_id": model_id}


class DashboardState(TypedDict):
    selected_model_id: str


class DashboardEnvelope(TypedDict):
    optional: NotRequired[DashboardState | None]
    required: Required[DashboardState]


class TypedDictSchemaThing(Stack(BaseModel)):
    __tablename__ = "typed_dict_schema_things"

    @POST
    def post(self, payload: DashboardEnvelope) -> dict[str, bool]:
        return {"ok": True}


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_stackemic_instance_sync_forces_runtime_cache_without_devtools(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))

    app = Stackemic(
        "sync-api",
        stacks=[SyncItem],
        database=testing_database_for([SyncItem]),
        mode="prod",
        runtime_tools="prod",
        project_root=tmp_path,
    )

    project_dir = get_project_cache_dir_by_key("sync-api")
    assert not (project_dir / "stackemic.artifacts.json").exists()

    result = app.sync()

    artifacts = _read_json(project_dir / "stackemic.artifacts.json")
    assert result["project_key"] == "sync-api"
    assert result["artifacts"].endswith("stackemic.artifacts.json")
    assert artifacts["version"] == 3
    assert any(endpoint["id"] == "SyncItem_get" for endpoint in artifacts["endpoints"].values())


def test_stackemic_module_sync_function_uses_same_instance_api(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))

    app = Stackemic(
        "module-sync-api",
        stacks=[ModuleSyncThing],
        database=testing_database_for([ModuleSyncThing]),
        mode="prod",
        runtime_tools="prod",
        project_root=tmp_path,
    )

    result = sync(app)

    assert result["project_key"] == "module-sync-api"
    assert (get_project_cache_dir_by_key("module-sync-api") / "stackemic.artifacts.json").exists()


def test_stackemic_sync_generates_client_contract_for_path_converter(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))

    app = Stackemic(
        "path-converter-sync-api",
        stacks=[PathConverterThing],
        database=testing_database_for([PathConverterThing]),
        mode="prod",
        runtime_tools="prod",
        project_root=tmp_path,
    )

    result = app.sync()

    artifacts = _read_json(Path(result["artifacts"]))
    endpoints = [
        endpoint
        for endpoint in artifacts["endpoints"].values()
        if endpoint["id"] == "PathConverterThing_by_model_path"
    ]
    assert len(endpoints) == 1
    assert all(":path}" not in endpoint["path"] for endpoint in artifacts["endpoints"].values())
    endpoint = endpoints[0]
    assert endpoint["path"].endswith("/path_converter_things/models/{model_id}")
    assert endpoint["path_params"] == ["model_id"]
    stack = next(
        stack for stack in artifacts["stacks"].values() if "by_model_path" in stack["methods"]
    )
    method = stack["methods"]["by_model_path"]
    assert method["path"] == endpoint["path"]
    assert method["path_params"] == ["model_id"]


def test_stackemic_sync_preserves_required_and_not_required_typed_dict_fields(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))

    app = Stackemic(
        "typed-dict-schema-sync-api",
        stacks=[TypedDictSchemaThing],
        database=testing_database_for([TypedDictSchemaThing]),
        mode="prod",
        runtime_tools="prod",
        project_root=tmp_path,
    )

    result = app.sync()

    artifacts = _read_json(Path(result["artifacts"]))
    endpoint = next(
        endpoint
        for endpoint in artifacts["endpoints"].values()
        if endpoint["id"] == "TypedDictSchemaThing_post"
    )
    payload_schema = endpoint["request_schema"]["properties"]["payload"]
    assert payload_schema["required"] == ["required"]
    assert payload_schema["properties"]["optional"] == {
        "anyOf": [
            {
                "type": "object",
                "properties": {"selected_model_id": {"type": "string"}},
                "required": ["selected_model_id"],
            },
            {"type": "null"},
        ]
    }
    assert payload_schema["properties"]["required"] == {
        "type": "object",
        "properties": {"selected_model_id": {"type": "string"}},
        "required": ["selected_model_id"],
    }
    assert "x-stackemic-unsupported-annotation" not in str(payload_schema)


def test_stackemic_sync_cli_loads_app_ref_and_writes_runtime_cache(
    tmp_path: Path, monkeypatch
) -> None:
    cache_dir = tmp_path / "cache"
    module_dir = tmp_path / "appmod"
    module_dir.mkdir()
    (module_dir / "sync_app.py").write_text(
        """
from pathlib import Path

from stackemic import BaseModel, GET, Stack, Stackemic
from stackemic.databases import SQLite


class Item(Stack(BaseModel)):
    __tablename__ = "cli_sync_items"

    @GET
    def get(self):
        return {"ok": True}


def create_app(project_root=None, **_kwargs):
    root = Path(project_root or ".")
    return Stackemic(
        "cli-sync-api",
        stacks=[Item],
        database=SQLite(root / "cli-sync.db"),
        mode="prod",
        runtime_tools="prod",
        project_root=root,
    )
""",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(module_dir))
    sync_app = importlib.import_module("sync_app")
    app = sync_app.create_app(project_root=tmp_path)
    with migration_connection(app.database_runtime.engine) as connection:
        prepare_database(migration_target(app), connection, app=app)

    exit_code = main(
        [
            "sync",
            "sync_app:create_app",
            "--project-root",
            str(tmp_path),
            "--cache-dir",
            str(cache_dir),
        ]
    )

    assert exit_code == 0
    project_dir = cache_dir / "projects" / "cli-sync-api"
    artifacts = _read_json(project_dir / "stackemic.artifacts.json")
    assert artifacts["version"] == 3
    assert any(endpoint["id"] == "Item_get" for endpoint in artifacts["endpoints"].values())
    assert "sync_app" in sys.modules
