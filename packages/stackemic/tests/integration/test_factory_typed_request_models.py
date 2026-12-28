"""Factory Artefacts publish one typed request model per catalog entry."""

# Factory source bindings such as data and op are injected by the Factory metaclass.
# ruff: noqa: F821

import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import create_model
from stackemic import POST, Artefact, BaseModel, Factory, Stackemic
from stackemic.databases import SQLite
from stackemic.tooling.testing.helpers import LifespanTestClient

_JSON_TYPES: dict[str, type] = {"string": str, "integer": int, "boolean": bool}

_CATALOG: dict[str, dict[str, Any]] = {
    "tabs_open": {
        "type": "object",
        "properties": {"workspace_id": {"type": "string"}, "surface": {"type": "string"}},
        "required": ["workspace_id", "surface"],
    },
    "tabs_close": {
        "type": "object",
        "properties": {"workspace_id": {"type": "string"}, "label": {"type": "string"}},
        "required": ["workspace_id", "label"],
    },
    "tabs_move": {
        "type": "object",
        "properties": {
            "workspace_id": {"type": "string"},
            "index": {"type": "integer"},
            "pinned": {"type": "boolean"},
        },
        "required": ["workspace_id", "index"],
    },
}


def _request_model(name: str, schema: dict[str, Any]) -> type:
    required = set(schema.get("required", ()))
    fields = {
        field: (_JSON_TYPES[spec["type"]], ... if field in required else None)
        for field, spec in schema["properties"].items()
    }
    return create_model(f"{name.title().replace('_', '')}Request", **fields)


class HostOperations(Factory):
    tag = "host_operations"

    def load(self):
        return SimpleNamespace(
            ops=[
                SimpleNamespace(name=name, model=_request_model(name, schema))
                for name, schema in _CATALOG.items()
            ]
        )

    for op in data.ops:

        class Operation(Artefact(BaseModel)):
            __name__ = op.name
            opname: str = op.name

            @POST
            def call(self, body: op.model):
                return {"op": op.name, "body": body.model_dump(exclude_none=True)}


def _api(database: SQLite, project_root: Path | None = None) -> Stackemic:
    from stackemic.adapters.fastmcp import FastMCPAdapter
    from stackemic.adapters.starlette import StarletteAdapter

    return Stackemic(
        "host-operations",
        factories=[HostOperations],
        database=database,
        adapters=[StarletteAdapter(), FastMCPAdapter()],
        mode="dev",
        schema_management={"mode": "bootstrap"},
        policy_defaults={"auth": {"enabled": False, "required": False}},
        project_root=project_root,
    )


@pytest.mark.integration
def test_factory_publishes_one_mcp_input_schema_per_catalog_entry() -> None:
    api = _api(SQLite())
    api.fastmcp.server(
        "operations",
        endpoints={f"{name}.call": {} for name in _CATALOG},
        access="public",
    )

    tools = {tool.name: tool for tool in asyncio.run(api.mcp.server("operations").list_tools())}

    assert set(tools) == {f"{name}_call" for name in _CATALOG}
    for name, schema in _CATALOG.items():
        body = tools[f"{name}_call"].parameters["properties"]["body"]
        assert set(body["properties"]) == set(schema["properties"])
        assert set(body["required"]) == set(schema["required"])
        for field, spec in schema["properties"].items():
            assert spec["type"] in str(body["properties"][field])


@pytest.mark.integration
def test_factory_routes_validate_their_own_request_model(tmp_path) -> None:
    api = _api(SQLite(str(tmp_path / "operations.db")), tmp_path)

    with LifespanTestClient(api.app) as client:
        opened = client.post(
            "/tabs_open/call", json={"body": {"workspace_id": "w", "surface": "code"}}
        )
        wrong_shape = client.post(
            "/tabs_close/call", json={"body": {"workspace_id": "w", "surface": "code"}}
        )
        wrong_type = client.post(
            "/tabs_move/call", json={"body": {"workspace_id": "w", "index": "first"}}
        )

    assert opened.status_code == 201, opened.text
    assert opened.json()["body"] == {"workspace_id": "w", "surface": "code"}
    assert wrong_shape.status_code == 422
    assert "body.label" in wrong_shape.text
    assert wrong_type.status_code == 422
    assert "body.index" in wrong_type.text


@pytest.mark.integration
def test_factory_artefacts_without_tablename_create_no_tables(tmp_path) -> None:
    path = tmp_path / "operations.db"
    api = _api(SQLite(str(path)), tmp_path)

    with LifespanTestClient(api.app):
        pass

    with closing(sqlite3.connect(path)) as connection, connection:
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
    assert not tables & set(_CATALOG)
    assert not any(name.startswith("tabs_") for name in tables)
