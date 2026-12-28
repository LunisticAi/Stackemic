from pathlib import Path

import pytest
from stackemic.tooling.analysis.metadata_types import (
    MetadataSource,
    metadata_snapshot_from_artifact_v3,
)


def _artifact(root: Path) -> dict:
    return {
        "version": 3,
        "generated_at": "2026-07-19T00:00:00Z",
        "application": {
            "id": "demo-app",
            "root": str(root.resolve()),
        },
        "base_url": "/api",
        "schemas": {},
        "models": {
            "pkg.models:User": {
                "module": "pkg.models",
                "name": "User",
                "table_name": "users",
                "fields": [
                    {
                        "name": "id",
                        "type": "int",
                        "required": True,
                        "constraints": {},
                    }
                ],
                "enums": {},
                "indexes": [],
                "routes": {
                    "list": {
                        "http_method": "GET",
                        "route": "",
                        "path": "/users",
                    }
                },
            }
        },
        "endpoints": {
            "endpoint_7fd912": {
                "id": "endpoint_7fd912",
                "method": "GET",
                "path": "/api/users",
                "summary": "List users",
                "description": "Returns all users.",
                "tags": ["users"],
                "path_params": [],
                "query_params": [],
                "path_param_schemas": {},
                "query_param_schemas": {},
                "request_required": False,
                "request_schema": None,
                "response_schema": {
                    "type": "array",
                    "items": {"$ref": "#/components/schemas/User"},
                },
                "response_transport": "json",
                "stream_item_schema": None,
                "success_status": "200",
                "options": {
                    "stream": False,
                    "is_async": True,
                    "validation": True,
                },
                "error_contract": {},
                "related_methods": [
                    {
                        "model_id": "pkg.models:User",
                        "model_name": "User",
                        "export_name": "UserStack",
                        "method_name": "list",
                        "init_schema": None,
                        "result_schema": {
                            "type": "array",
                            "items": {"$ref": "#/components/schemas/User"},
                        },
                    }
                ],
            }
        },
        "stacks": {
            "pkg.models:User": {
                "export_name": "UserStack",
                "model_name": "User",
                "module": "pkg.models",
                "primary_model_id": "pkg.models:User",
                "model_ids": ["pkg.models:User"],
                "constellation_ids": [],
                "surface_ids": [],
                "endpoint_ids": ["endpoint_7fd912"],
                "methods": {
                    "list": {
                        "endpoint_id": "endpoint_7fd912",
                        "http_method": "GET",
                        "path": "/api/users",
                        "path_params": [],
                        "query_params": [],
                        "has_body": False,
                        "request_required": False,
                        "request_schema": None,
                        "response_schema": {
                            "type": "array",
                            "items": {"$ref": "#/components/schemas/User"},
                        },
                    }
                },
            }
        },
        "exports": {"UserStack": "pkg.models:User"},
    }


def test_strict_v3_projection_uses_canonical_ownership_not_endpoint_ids(
    tmp_path: Path,
) -> None:
    snapshot = metadata_snapshot_from_artifact_v3(
        _artifact(tmp_path),
        source=MetadataSource(artifacts_path=tmp_path),
    )

    model = snapshot.models["pkg.models:User"]
    assert model.module == "pkg.models"
    assert model.name == "User"
    assert model.tablename == "users"
    assert model.fields[0].name == "id"

    route = snapshot.routes[0]
    assert route.id == "endpoint_7fd912"
    assert route.owner_id == "pkg.models:User"
    assert route.owner == "User"
    assert route.method_name == "list"
    assert route.http_method == "GET"
    assert route.options["is_async"] is True
    assert route.type_info["response_schema"]["type"] == "array"
    assert route.doc == {
        "summary": "List users",
        "description": "Returns all users.",
        "tags": ["users"],
    }
    assert "method_state" not in route.raw

    stack = snapshot.stacks["pkg.models:User"]
    assert stack.primary == "pkg.models:User"
    assert stack.models == ("pkg.models:User",)
    assert stack.endpoint_ids == ("endpoint_7fd912",)
    assert stack.methods == {"list": "endpoint_7fd912"}


def test_strict_v3_projection_accepts_non_persisted_models_without_table_names(
    tmp_path: Path,
) -> None:
    payload = _artifact(tmp_path)
    payload["models"]["stackemic.core.models.base:BaseModel"] = {
        "module": "stackemic.core.models.base",
        "name": "BaseModel",
        "fields": [],
        "enums": {},
        "indexes": [],
        "routes": {},
    }

    snapshot = metadata_snapshot_from_artifact_v3(
        payload,
        source=MetadataSource(artifacts_path=tmp_path),
    )

    model = snapshot.models["stackemic.core.models.base:BaseModel"]
    assert model.tablename is None
    assert model.route_base is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("table_name", ""),
        ("table_name", []),
        ("route_base", ""),
        ("route_base", []),
    ],
)
def test_strict_v3_projection_rejects_invalid_optional_model_metadata(
    tmp_path: Path,
    field: str,
    value: object,
) -> None:
    payload = _artifact(tmp_path)
    payload["models"]["pkg.models:User"][field] = value

    with pytest.raises(ValueError, match=rf"invalid {field}"):
        metadata_snapshot_from_artifact_v3(
            payload,
            source=MetadataSource(artifacts_path=tmp_path),
        )


def test_strict_v3_projection_rejects_contradictory_related_methods(
    tmp_path: Path,
) -> None:
    payload = _artifact(tmp_path)
    payload["endpoints"]["endpoint_7fd912"]["related_methods"][0]["method_name"] = "other"

    with pytest.raises(ValueError, match="ownership"):
        metadata_snapshot_from_artifact_v3(
            payload,
            source=MetadataSource(artifacts_path=tmp_path),
        )


def test_strict_v3_projection_rejects_contradictory_model_identity(
    tmp_path: Path,
) -> None:
    payload = _artifact(tmp_path)
    payload["models"]["pkg.models:User"]["module"] = "other.models"

    with pytest.raises(ValueError, match="model identity"):
        metadata_snapshot_from_artifact_v3(
            payload,
            source=MetadataSource(artifacts_path=tmp_path),
        )
