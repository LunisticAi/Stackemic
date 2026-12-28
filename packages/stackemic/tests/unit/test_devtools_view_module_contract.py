from __future__ import annotations

from pathlib import Path

from stackemic.runtime.devtools.devtools_view import compile_devtools_view


def _empty_runtime_topology() -> dict:
    return {
        "version": 2,
        "primary_adapter_output": "sdk",
        "adapters": {},
        "adapter_documents": {},
        "plugins": {},
        "stacks": {},
        "endpoint_exposure": {},
        "endpoint_adapter_entities": {},
        "route_endpoint_ids": {},
        "native_routes": {},
    }


def test_devtools_view_is_thin_orchestration_module() -> None:
    source = Path("packages/stackemic/src/stackemic/runtime/devtools/devtools_view.py").read_text(
        encoding="utf-8"
    )
    assert (
        "from .devtools_view_normalization import compile_devtools_view as _compile_devtools_view"
        in source
    )
    assert "def resolve_schema_refs(" not in source
    assert "def render_endpoint_snippets(" not in source
    assert "def _normalize_database_operations(" not in source
    assert callable(compile_devtools_view)


def test_devtools_view_surfaces_normalized_vector_metadata() -> None:
    view = compile_devtools_view(
        {
            "version": 3,
            "generated_at": "2026-01-01T00:00:00Z",
            "endpoints": {},
            "models": {},
            "stacks": {},
            "schemas": {},
        },
        {
            **_empty_runtime_topology(),
            "vectors": [
                {
                    "model_name": "ArticleVector",
                    "table_name": "articles_vectors",
                    "field": "embedding",
                    "dimension": 1536,
                    "provider": "lancedb",
                    "source_model": "Article",
                    "indexes": ["articles_vectors", 123, ""],
                },
                "ignored",
            ],
        },
    )

    assert view["vectors"] == (
        {
            "model_name": "ArticleVector",
            "table_name": "articles_vectors",
            "field": "embedding",
            "dimension": 1536,
            "provider": "lancedb",
            "source_model": "Article",
            "indexes": ("articles_vectors", "123"),
            "readiness": "unknown",
        },
    )


def test_devtools_view_surfaces_composed_application_identity() -> None:
    view = compile_devtools_view(
        {
            "version": 3,
            "generated_at": "2026-01-01T00:00:00Z",
            "endpoints": {},
            "models": {},
            "stacks": {},
            "schemas": {},
        },
        {
            **_empty_runtime_topology(),
            "applications": {
                "mcp": {
                    "mode": "preserve",
                    "mount_path": "/apps/mcp",
                    "project_key": "mcp-project",
                    "runtime_status": "ready",
                }
            },
        },
    )

    assert view["applications"] == {
        "mcp": {
            "name": "mcp",
            "mode": "preserve",
            "mount_path": "/apps/mcp",
            "project_key": "mcp-project",
            "runtime_status": "ready",
        }
    }
