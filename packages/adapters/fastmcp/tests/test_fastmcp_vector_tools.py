from __future__ import annotations

from types import SimpleNamespace

from stackemic.adapters.fastmcp.projection import map_endpoint_definition
from stackemic.adapters.sdk import ResolvedEndpointDefinition


def _route_spec(
    *,
    method_name: str = "search",
    http_method: str = "GET",
    parameters: dict | None = None,
):
    return SimpleNamespace(
        id=f"ArticleVector:{method_name}",
        owner="ArticleVector",
        method_name=method_name,
        http_method=http_method,
        path=f"/article-vectors/{method_name}",
        options=SimpleNamespace(stream=False),
        doc={},
        interfaces={},
        type_info=SimpleNamespace(parameters=parameters or {}),
    )


def _vector_metadata(**overrides):
    data = {
        "model_name": "ArticleVector",
        "table_name": "articles_vectors",
        "field": "embedding",
        "dimension": 1536,
        "provider": "lancedb",
        "source_model": "Article",
        "indexes": ("articles_vectors",),
        "readiness": "ready",
    }
    data.update(overrides)
    return SimpleNamespace(**data)


def _ctx(route, *, vectors=()):
    return SimpleNamespace(routes=(route,), vectors=tuple(vectors))


def _mapping(route, ctx):
    resolved = ResolvedEndpointDefinition(route=route, definition={})
    return map_endpoint_definition(resolved, ctx, server="default")[0]


def test_fastmcp_vector_search_is_tool_with_vector_metadata() -> None:
    route = _route_spec(parameters={"query_vector": list, "top_k": int})

    mapping = _mapping(route, _ctx(route, vectors=(_vector_metadata(),)))

    assert mapping.kind == "tool"
    assert mapping.tags == ("vector", "vector-search", "vector-provider:lancedb")
    assert mapping.description == "Search the articles_vectors vector index."
    assert mapping.vector_metadata == {
        "model_name": "ArticleVector",
        "table_name": "articles_vectors",
        "field": "embedding",
        "dimension": 1536,
        "provider": "lancedb",
        "source_model": "Article",
        "indexes": ("articles_vectors",),
        "readiness": "ready",
    }


def test_fastmcp_non_vector_query_search_maps_to_tool() -> None:
    route = _route_spec(parameters={"query": str})

    mapping = _mapping(route, _ctx(route))

    assert mapping.kind == "tool"
    assert mapping.vector_metadata is None
    assert "vector" not in mapping.tags


def test_fastmcp_vector_reindex_is_tool_with_readiness_metadata() -> None:
    route = _route_spec(method_name="reindex", http_method="POST")

    mapping = _mapping(
        route,
        _ctx(route, vectors=(_vector_metadata(readiness="configured"),)),
    )

    assert mapping.kind == "tool"
    assert mapping.tags == ("vector", "vector-reindex", "vector-provider:lancedb")
    assert mapping.description == "Rebuild the articles_vectors vector index."
    assert mapping.vector_metadata["readiness"] == "configured"
