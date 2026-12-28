from __future__ import annotations

import json
from pathlib import Path

from stackemic.runtime.codegen.artifacts.client_generation.generator import (
    ClientGenerationOptions,
    generate_typescript,
)


def _manifest(tmp_path: Path) -> dict[str, object]:
    return {
        "application": {
            "id": "client-generator-dedupe-tests",
            "root": str(tmp_path.resolve()),
        },
        "applications": {},
        "base_url": "/api",
    }


def _registered_stack_catalog(*model_ids: str) -> dict[str, dict[str, object]]:
    """Stack catalog entries for stacks registered directly on their model."""
    return {
        model_id: {
            "export_name": model_id.split(":")[-1],
            "primary_model_id": model_id,
            "model_ids": [model_id],
        }
        for model_id in model_ids
    }


def test_endpoints_keep_same_path_multi_verb_operations(tmp_path: Path):
    openapi = {
        "openapi": "3.1.0",
        "paths": {
            "/api/things": {
                "get": {
                    "operationId": "Thing.list_api_things_get",
                    "responses": {"200": {"description": "ok"}},
                },
                "post": {
                    "operationId": "Thing.create_api_things_post",
                    "requestBody": {
                        "required": True,
                        "content": {"application/json": {"schema": {"type": "object"}}},
                    },
                    "responses": {"200": {"description": "ok"}},
                },
            }
        },
    }

    model_catalog: dict = {}
    opts = ClientGenerationOptions(
        base_url="/api",
        emit_openapi_json=False,
        emit_router_json=False,
    )

    summary = generate_typescript(
        _manifest(tmp_path),
        openapi=openapi,
        router=None,
        model_catalog=model_catalog,
        output_dir=tmp_path,
        options=opts,
    )
    payload = (tmp_path / summary["artifacts"]).read_text(encoding="utf-8")
    assert "Thing.list_api_things_get" in payload
    assert "Thing.create_api_things_post" in payload


def test_endpoints_keep_get_and_post_routes_with_same_path(tmp_path: Path):
    openapi = {
        "openapi": "3.1.0",
        "paths": {
            "/api/widgets": {
                "get": {
                    "operationId": "Widgets.list_api_widgets_get",
                    "responses": {"200": {"description": "ok"}},
                }
            },
            "/api/widgets/{id}": {
                "get": {
                    "operationId": "Widgets.get_api_widget_by_id_get",
                    "responses": {"200": {"description": "ok"}},
                }
            },
        },
    }

    opts = ClientGenerationOptions(
        base_url="/api",
        emit_openapi_json=False,
        emit_router_json=False,
    )
    summary = generate_typescript(
        _manifest(tmp_path),
        openapi=openapi,
        router=None,
        model_catalog={},
        output_dir=tmp_path,
        options=opts,
    )
    artifact_path = Path(summary["artifacts"])
    assert artifact_path.exists()
    payload = artifact_path.read_text(encoding="utf-8")
    assert '"method": "GET"' in payload
    assert "Widgets.list_api_widgets_get" in payload
    assert "Widgets.get_api_widget_by_id_get" in payload


def test_hashed_operation_ids_with_ordinal_suffix_are_normalized_for_stack_mapping(
    tmp_path: Path,
):
    raw_operation_id = "DebugOps.blocks.GET._debug_blocks.76daa85e.5"
    openapi = {
        "openapi": "3.1.0",
        "paths": {
            "/api/debug/blocks": {
                "get": {
                    "operationId": raw_operation_id,
                    "parameters": [
                        {
                            "name": "db",
                            "in": "query",
                            "required": False,
                            "schema": {"type": "string"},
                        }
                    ],
                    "responses": {
                        "200": {
                            "description": "ok",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/DebugBlocksResponse"}
                                }
                            },
                        }
                    },
                }
            }
        },
        "components": {
            "schemas": {
                "DebugBlocksResponse": {
                    "type": "object",
                    "properties": {"blocks": {"type": "array", "items": {"type": "object"}}},
                    "required": ["blocks"],
                }
            }
        },
    }
    model_catalog = {
        "demo:DebugOps": {
            "module": "opera_debug",
            "name": "DebugOps",
            "routes": {
                "blocks": {
                    "http_method": "GET",
                    "path": "/api/debug/blocks",
                    "openapi_path": "/api/debug/blocks",
                    "operation_id": raw_operation_id,
                }
            },
        }
    }
    opts = ClientGenerationOptions(
        base_url="/api",
        emit_openapi_json=False,
        emit_router_json=False,
    )

    summary = generate_typescript(
        _manifest(tmp_path),
        openapi=openapi,
        router=None,
        model_catalog=model_catalog,
        stack_catalog=_registered_stack_catalog("demo:DebugOps"),
        output_dir=tmp_path,
        options=opts,
    )
    payload = json.loads(Path(summary["artifacts"]).read_text(encoding="utf-8"))
    debug_stack = payload["stacks"]["demo:DebugOps"]
    endpoint_id = debug_stack["methods"]["blocks"]["endpoint_id"]

    assert endpoint_id in payload["endpoints"]
    assert endpoint_id != raw_operation_id
    assert raw_operation_id not in payload["endpoints"]
    assert endpoint_id.startswith("DebugOps_blocks_")
    assert payload["endpoints"][endpoint_id]["path"] == "/api/debug/blocks"


def test_related_methods_include_request_and_response_schema_from_endpoint_mapping(
    tmp_path: Path,
):
    raw_operation_id = "DebugOps.create.POST._debug_blocks.76daa85e.5"
    openapi = {
        "openapi": "3.1.0",
        "paths": {
            "/api/debug/blocks": {
                "post": {
                    "operationId": raw_operation_id,
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {"$ref": "#/components/schemas/DebugBlockCreateInput"}
                            }
                        },
                    },
                    "responses": {
                        "201": {
                            "description": "created",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "$ref": "#/components/schemas/DebugBlockCreateOutput"
                                    }
                                }
                            },
                        }
                    },
                }
            }
        },
        "components": {
            "schemas": {
                "DebugBlockCreateInput": {
                    "type": "object",
                    "properties": {"db": {"type": "string"}},
                    "required": ["db"],
                },
                "DebugBlockCreateOutput": {
                    "type": "object",
                    "properties": {"ok": {"type": "boolean"}},
                    "required": ["ok"],
                },
            }
        },
    }
    model_catalog = {
        "demo:DebugOps": {
            "module": "opera_debug",
            "name": "DebugOps",
            "routes": {
                "create": {
                    "http_method": "POST",
                    "path": "/api/debug/blocks",
                    "openapi_path": "/api/debug/blocks",
                    "operation_id": raw_operation_id,
                }
            },
        }
    }
    opts = ClientGenerationOptions(
        base_url="/api",
        emit_openapi_json=False,
        emit_router_json=False,
    )

    summary = generate_typescript(
        _manifest(tmp_path),
        openapi=openapi,
        router=None,
        model_catalog=model_catalog,
        stack_catalog=_registered_stack_catalog("demo:DebugOps"),
        output_dir=tmp_path,
        options=opts,
    )
    payload = json.loads(Path(summary["artifacts"]).read_text(encoding="utf-8"))
    endpoint_id = payload["stacks"]["demo:DebugOps"]["methods"]["create"]["endpoint_id"]
    related = payload["endpoints"][endpoint_id]["related_methods"]
    assert len(related) == 1
    assert related[0]["method_name"] == "create"
    assert related[0]["init_schema"] == {"$ref": "#/components/schemas/DebugBlockCreateInput"}
    assert related[0]["result_schema"] == {"$ref": "#/components/schemas/DebugBlockCreateOutput"}
