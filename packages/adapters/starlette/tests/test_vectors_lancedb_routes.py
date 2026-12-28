from __future__ import annotations

import pytest
from stackemic import GET, BaseModel, Stack, Stackemic, tenant_scope
from stackemic.adapters.lancedb import LanceDB
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
from stackemic.tooling.testing.helpers import testing_database_for

from examples.vector_search_lancedb import build_app
from packages.stackemic.tests.integration._vector_lancedb_scenarios import build_channel_app


@pytest.mark.integration
def test_starlette_routes_bind_session_and_lancedb_vectors(tmp_path) -> None:
    api = build_app(tmp_path)
    client = TestClient(api.app)

    with tenant_scope("default"):
        created = client.post(
            "/api/documents/add",
            json={
                "title": "Stackemic vectors",
                "body": "LanceDB stores local embeddings for semantic retrieval.",
            },
        )
        searched = client.get(
            "/api/documents/search",
            params={"query": "local semantic retrieval", "limit": 1},
        )

    assert created.status_code == 201
    assert created.json() == {"id": 1, "title": "Stackemic vectors"}
    assert searched.status_code == 200
    assert searched.json()[0]["id"] == 1
    assert isinstance(searched.json()[0]["score"], float)


@pytest.mark.integration
def test_starlette_endpoint_sees_lancedb_vector_capability(tmp_path) -> None:
    class Probe(Stack(BaseModel)):
        __tablename__ = "vector_capability_probe"

        @GET("capabilities")
        def capabilities(self) -> dict[str, object]:
            vectors = self.capabilities.vectors
            return {
                "vectors": vectors.enabled,
                "reason": vectors.reason,
                "backend": vectors.metadata.get("backend"),
            }

    api = Stackemic(
        "vector-capability",
        stacks=[Probe],
        database=testing_database_for([Probe]),
        vectors=LanceDB(uri=str(tmp_path / "lancedb")),
        prefix="/api",
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    client = TestClient(api.app)

    response = client.get("/api/vector_capability_probe/capabilities")

    assert response.status_code == 200
    assert response.json() == {"vectors": True, "reason": None, "backend": "lancedb"}


@pytest.mark.integration
def test_starlette_routes_cover_channel_vector_tenant_filters_and_delete(tmp_path) -> None:
    api = build_channel_app(tmp_path)
    client = TestClient(api.app)

    with tenant_scope("kb-a"):
        first = client.post(
            "/api/channel_vectors/index",
            json={
                "artifact_id": "kb-a-doc-1",
                "kb_id": "kb-a",
                "vector_text": "python vector guide",
                "channel": "docs",
                "path": "docs/python.md",
                "kind": "doc",
            },
        )
    with tenant_scope("kb-b"):
        other_tenant = client.post(
            "/api/channel_vectors/index",
            json={
                "artifact_id": "kb-b-doc-1",
                "kb_id": "kb-b",
                "vector_text": "python vector guide other tenant",
                "channel": "docs",
                "path": "docs/python.md",
                "kind": "doc",
            },
        )

    with tenant_scope("kb-a"):
        searched = client.get(
            "/api/channel_vectors/search",
            params={
                "kb_id": "kb-a",
                "query": "python vector guide",
                "channel_filter": "docs",
                "path_prefix": "docs/",
                "limit": 10,
            },
        )

    assert first.status_code == 201
    assert other_tenant.status_code == 201
    assert searched.status_code == 200
    assert [row["artifact_id"] for row in searched.json()] == ["kb-a-doc-1"]

    with tenant_scope("kb-a"):
        deleted = client.delete("/api/channel_vectors/kb-a-doc-1")
        searched_after_delete = client.get(
            "/api/channel_vectors/search",
            params={
                "kb_id": "kb-a",
                "query": "python vector guide",
                "channel_filter": "docs",
                "path_prefix": "docs/",
                "limit": 10,
            },
        )

    assert deleted.status_code == 200
    assert deleted.json() == {"artifact_id": "kb-a-doc-1", "deleted": 1}
    assert searched_after_delete.status_code == 200
    assert searched_after_delete.json() == []
