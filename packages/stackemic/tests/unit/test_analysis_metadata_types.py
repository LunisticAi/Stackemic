from pathlib import Path

from stackemic.tooling.analysis.metadata_types import (
    MetadataArtifacts,
    MetadataSource,
    metadata_snapshot_from_config,
)


def test_metadata_snapshot_from_config_parses_strict_structures() -> None:
    config = {
        "models": {
            "app.models:User": {
                "name": "User",
                "module": "app.models",
                "tablename": "users",
                "route_base": "users",
                "fields": [
                    {
                        "name": "id",
                        "type": "int",
                        "required": True,
                    }
                ],
                "enums": {"status": ["draft"]},
                "indexes": ["uq_users_id"],
            }
        },
        "routes": [
            {
                "id": "User:GET:/users/{id}",
                "owner": "User",
                "path": "/users/{id}",
                "http_method": "GET",
                "method_name": "get",
                "type_info": {"parameters": {"id": "int"}, "return_type": "User"},
                "options": {"bulk": False},
            }
        ],
        "stacks": {
            "users": {
                "name": "users",
                "primary": "app.models:User",
                "models": ["app.models:User"],
                "plugins": [],
            }
        },
    }
    snapshot = metadata_snapshot_from_config(
        config,
        project_root=Path("/tmp/project"),
        source=MetadataSource(module="app", symbol="app"),
        artifacts=MetadataArtifacts(
            router={"generated": True},
            devtools_view={"version": 5, "endpoints": {"User_get": {}}},
        ),
    )

    assert not snapshot.diagnostics
    assert snapshot.models["app.models:User"].tablename == "users"
    assert snapshot.models["app.models:User"].fields[0].name == "id"
    assert snapshot.routes[0].http_method == "GET"
    assert snapshot.routes[0].owner_id == "app.models:User"
    assert "generated" in snapshot.artifacts.router
    assert snapshot.artifacts.devtools_view["version"] == 5
    assert snapshot.source.module == "app"


def test_metadata_snapshot_from_config_rejects_stringified_config() -> None:
    snapshot = metadata_snapshot_from_config(
        "{'models': {}}",
        project_root=Path("/tmp/project"),
        source=MetadataSource(module="app"),
        artifacts=MetadataArtifacts(),
    )

    assert any(diag.code == "STACKEMIC_METADATA_CONFIG_INVALID" for diag in snapshot.diagnostics)
    assert snapshot.config == {}
    assert snapshot.models == {}
    assert snapshot.routes == ()


def test_metadata_snapshot_from_config_requires_structured_sections() -> None:
    snapshot = metadata_snapshot_from_config(
        {"models": "{}", "routes": {}, "stacks": []},
        project_root=Path("/tmp/project"),
        source=MetadataSource(module="app"),
        artifacts=MetadataArtifacts(),
    )

    codes = {diag.code for diag in snapshot.diagnostics}
    assert codes == {"STACKEMIC_METADATA_CONFIG_INVALID"}
    assert len(snapshot.diagnostics) == 3
