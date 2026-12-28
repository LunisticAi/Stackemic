from __future__ import annotations

import pytest
from stackemic import tenant_scope
from stackemic.vectors import VectorError

from examples.vector_search_lancedb import Document, build_app
from packages.stackemic.tests.integration._vector_lancedb_scenarios import (
    ChannelVector,
    build_channel_app,
)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_lancedb_vectors_work_through_app_astack(tmp_path) -> None:
    app = build_app(tmp_path)

    async with app.app.router.lifespan_context(app.app):
        with tenant_scope("default"):
            created = await app.astack(Document).add(
                title="Stackemic vectors",
                body="LanceDB stores local embeddings for semantic retrieval.",
            )
            results = await app.astack(Document).search(
                query="local semantic retrieval",
                limit=1,
            )

    assert created == {"id": 1, "title": "Stackemic vectors"}
    assert results[0]["id"] == 1
    assert isinstance(results[0]["score"], float)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_channel_vector_endpoints_cover_tenant_filters_delete_and_reindex(tmp_path) -> None:
    app = build_channel_app(tmp_path)
    channel = app.astack(ChannelVector)

    async with app.app.router.lifespan_context(app.app):
        with tenant_scope("kb-a"):
            await channel.index(
                artifact_id="kb-a-doc-1",
                kb_id="kb-a",
                vector_text="python vector guide",
                channel="docs",
                path="docs/python.md",
                kind="doc",
            )
            await channel.index(
                artifact_id="kb-a-note-1",
                kb_id="kb-a",
                vector_text="python release note",
                channel="notes",
                path="notes/release.md",
                kind="note",
            )

        with tenant_scope("kb-b"):
            await channel.index(
                artifact_id="kb-b-doc-1",
                kb_id="kb-b",
                vector_text="python vector guide other tenant",
                channel="docs",
                path="docs/python.md",
                kind="doc",
            )

        with tenant_scope("kb-a"):
            await channel.index(
                artifact_id="kb-a-deleted-1",
                kb_id="kb-a",
                vector_text="python stale tombstone",
                channel="docs",
                path="docs/stale.md",
                kind="deleted",
            )
            kb_a_docs = await channel.search(
                kb_id="kb-a",
                query="python vector guide",
                channel_filter="docs",
                path_prefix="docs/",
                limit=10,
            )

        assert [row["artifact_id"] for row in kb_a_docs] == ["kb-a-doc-1"]
        assert kb_a_docs[0]["kb_id"] == "kb-a"
        assert kb_a_docs[0]["channel"] == "docs"
        assert kb_a_docs[0]["path"] == "docs/python.md"
        assert isinstance(kb_a_docs[0]["score"], float)

        with tenant_scope("kb-b"):
            kb_b_docs = await channel.search(
                kb_id="kb-b",
                query="python vector guide",
                channel_filter="docs",
                path_prefix="docs/",
                limit=10,
            )

        assert [row["artifact_id"] for row in kb_b_docs] == ["kb-b-doc-1"]

        with tenant_scope("kb-a"):
            deleted = await channel.remove(artifact_id="kb-a-doc-1")
            assert deleted == {"artifact_id": "kb-a-doc-1", "deleted": 1}

            after_delete = await channel.search(
                kb_id="kb-a",
                query="python vector guide",
                channel_filter="docs",
                path_prefix="docs/",
                limit=10,
            )

        assert after_delete == []

        with pytest.raises(VectorError, match="tenant scoped"):
            await channel.rebuild_index()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_tenant_deletes_many_vectors_in_one_call_and_leaves_other_tenants_alone(
    tmp_path,
) -> None:
    app = build_channel_app(tmp_path)
    channel = app.astack(ChannelVector)

    async with app.app.router.lifespan_context(app.app):
        for kb_id in ("kb-a", "kb-b"):
            with tenant_scope(kb_id):
                for number in range(4):
                    await channel.index(
                        artifact_id=f"doc-{number}",
                        kb_id=kb_id,
                        vector_text=f"python guide {number}",
                        channel="docs",
                        path=f"docs/{number}.md",
                        kind="doc",
                    )

        with tenant_scope("kb-a"):
            removed = await channel.remove_many(artifact_ids=["doc-0", "doc-1", "doc-2"])
            left_in_a = await channel.search(kb_id="kb-a", query="python guide", limit=10)
        with tenant_scope("kb-b"):
            left_in_b = await channel.search(kb_id="kb-b", query="python guide", limit=10)

    assert removed == {"deleted": 3}
    assert [row["artifact_id"] for row in left_in_a] == ["doc-3"]
    assert sorted(row["artifact_id"] for row in left_in_b) == [f"doc-{n}" for n in range(4)]


@pytest.mark.integration
def test_channel_vector_config_exposes_role_metadata(tmp_path) -> None:
    app = build_channel_app(tmp_path)
    config = app.config

    vector = next(spec.vector for spec in config.models.values() if spec.name == "ChannelVector")
    assert "backend" not in vector
    assert vector["upsert_key"] == "artifact_id"
    assert vector["tenant_key"] == "kb_id"
    assert vector["text_field"] == "vector_text"
    assert vector["tablename"] == "channel_vectors"
    assert vector["embedding"] == {
        "name": "semantic",
        "field": "vector",
        "dimension": 3,
    }


@pytest.mark.integration
def test_default_lancedb_uri_lives_in_the_data_location(tmp_path, monkeypatch) -> None:
    from stackemic import Stackemic
    from stackemic.adapters.lancedb import LanceDB
    from stackemic.databases import SQLite

    from examples.vector_search_lancedb import Document, SharedWords

    monkeypatch.delenv("STACKEMIC_FILES_ROOT", raising=False)
    app = Stackemic(
        "lancedb_default_location",
        stacks=[Document],
        database=SQLite(str(tmp_path / "app.db")),
        vectors=LanceDB(),
        embeddings={"semantic": SharedWords()},
        mode="dev",
        project_root=tmp_path,
        policy_defaults={"auth": {"enabled": False, "required": False}},
        schema_management={"mode": "bootstrap"},
    )

    expected = str(tmp_path / ".stackemic/files/data/_stackemic/lancedb")
    assert app.vector_backend_configs["lancedb"]["uri"] == expected
