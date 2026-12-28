from __future__ import annotations

import pytest
from stackemic.adapters.swagger.openapi import openapi_payload_from_artifacts


def test_openapi_payload_from_artifacts_uses_payload_openapi() -> None:
    payload = {"servers": [{"url": "http://old"}], "paths": {"/": {}}, "openapi": "3.0.0"}

    result = openapi_payload_from_artifacts(payload, target_base_url=None)

    assert result["servers"] == [{"url": "http://old"}]


def test_openapi_payload_from_artifacts_replaces_servers_when_target_base_url_set() -> None:
    payload = {"openapi": "3.0.0", "servers": [{"url": "http://old"}], "paths": {}}

    result = openapi_payload_from_artifacts(payload, target_base_url="http://127.0.0.1:9000")

    assert result["servers"] == [{"url": "http://127.0.0.1:9000"}]


def test_openapi_payload_from_artifacts_uses_runtime_origin_when_no_target_base_url() -> None:
    payload = {"openapi": "3.0.0", "servers": [{"url": "http://old"}], "paths": {}}

    result = openapi_payload_from_artifacts(
        payload, target_base_url=None, runtime_origin="http://127.0.0.1:8000"
    )

    assert result["servers"] == [{"url": "http://127.0.0.1:8000"}]


def test_openapi_payload_from_artifacts_prefers_target_base_url_over_runtime_origin() -> None:
    payload = {"openapi": "3.0.0", "servers": [{"url": "http://old"}], "paths": {}}

    result = openapi_payload_from_artifacts(
        payload,
        target_base_url="https://swagger.example",
        runtime_origin="http://127.0.0.1:8000",
    )

    assert result["servers"] == [{"url": "https://swagger.example"}]


def test_openapi_payload_from_artifacts_defaults_to_root_servers_when_missing() -> None:
    payload = {"openapi": "3.0.0", "paths": {}, "components": {}}

    result = openapi_payload_from_artifacts(payload, target_base_url=None)

    assert result["servers"] == [{"url": "/"}]


def test_openapi_payload_from_artifacts_preserves_canonical_vector_extension() -> None:
    payload = {
        "openapi": "3.0.0",
        "paths": {},
        "components": {},
        "x-stackemic-vectors": [
            {
                "model_name": "ArticleVector",
                "table_name": "articles_vectors",
                "field": "embedding",
                "dimension": 1536,
                "provider": "lancedb",
                "source_model": "Article",
                "indexes": ["articles_vectors"],
                "readiness": "ready",
            }
        ],
    }

    result = openapi_payload_from_artifacts(payload, target_base_url=None)

    assert result["x-stackemic-vectors"] == [
        {
            "model_name": "ArticleVector",
            "table_name": "articles_vectors",
            "field": "embedding",
            "dimension": 1536,
            "provider": "lancedb",
            "source_model": "Article",
            "indexes": ["articles_vectors"],
            "readiness": "ready",
        }
    ]


def test_openapi_payload_from_artifacts_missing_openapi_raises() -> None:
    with pytest.raises(KeyError):
        openapi_payload_from_artifacts({}, target_base_url=None)


def test_openapi_payload_from_artifacts_openapi_non_mapping_raises() -> None:
    with pytest.raises(TypeError):
        openapi_payload_from_artifacts({"openapi": []}, target_base_url=None)


@pytest.mark.parametrize(
    "mount,target,public_target",
    [
        ("/_stackemic/swagger", None, None),
        ("/reference", "https://api.example.test", "https://api.example.test"),
        (
            "/reference",
            "https://reader:private-password@api.example.test/v1?key=private-key#private-fragment",
            "https://api.example.test/v1",
        ),
    ],
)
def test_swagger_documentation_matches_configured_routes(mount, target, public_target) -> None:
    import tomllib
    from pathlib import Path
    from types import SimpleNamespace

    from stackemic.adapters.sdk import (
        AdapterDocumentationContext,
        RuntimeToolsConfig,
        validate_adapter_documentation,
    )
    from stackemic.adapters.swagger.config import SwaggerAdapterConfig
    from stackemic.adapters.swagger.documentation import PACKAGE_REQUIREMENTS, create_documentation

    ctx = SimpleNamespace(
        output_name="docs",
        adapter_name="swagger",
        app_name="Example",
        runtime_tools=RuntimeToolsConfig(),
        bindings=SimpleNamespace(owner_app=None),
    )
    config = SwaggerAdapterConfig(mount_path=mount, target_base_url=target, title="Configured API")
    context = AdapterDocumentationContext(
        artifacts={},
        openapi={"openapi": "3.1.0", "paths": {}},
        route_endpoint_ids={},
        runtime_origin="https://runtime.example.test",
        plugin_applications={},
    )
    document = validate_adapter_documentation(
        create_documentation(ctx, config).project(context).document,
        output_name="docs",
        adapter_name="swagger",
        route_endpoint_ids={},
        plugin_ids=(),
    )
    assert len(document["entities"]) == 1
    entity = document["entities"][0]
    assert entity["route_id"] is None and entity["origin"] == "infrastructure"
    assert entity["native_contract"] == {
        "document_path": mount + "/openapi.json",
        "dashboard_path": mount + "/",
        "title": "Configured API",
        "target_base_url": public_target,
    }
    assert "paths" not in entity["native_contract"]
    dependencies = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())[
        "project"
    ]["dependencies"]
    assert {p["distribution"] + p["version_specifier"] for p in PACKAGE_REQUIREMENTS} == set(
        dependencies
    )
