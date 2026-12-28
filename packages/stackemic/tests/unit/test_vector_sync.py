"""Tests for VectorSync mutation primitives and Vectors proxy wiring."""

from __future__ import annotations

from datetime import timedelta
from typing import Literal
from unittest.mock import AsyncMock, MagicMock

import pytest
from stackemic import tenant_scope
from stackemic.core.identity.tenancy import qualify_tenant_identity
from stackemic.embeddings import EmbeddingIdentity
from stackemic.vectors import (
    Embed,
    IndexInfo,
    Key,
    ReconcileResult,
    Revision,
    ScanPage,
    Scope,
    Tenant,
    Vector,
    Vectors,
    VectorSync,
)
from stackemic.vectors.backend import (
    VectorBackend,
    VectorDimensionMismatchError,
    VectorError,
    VectorIndexNotFoundError,
)
from stackemic.vectors.identity import vector_metric, vector_schema_identity
from stackemic.vectors.model import VectorModel
from stackemic.vectors.query import VectorQuery

# ---------------------------------------------------------------------------
# Fake model helpers
# ---------------------------------------------------------------------------


class FakeModel(VectorModel):
    __tablename__ = "fake_vectors"

    id: str
    vector: Vector[384]


class DocumentChunk(VectorModel):
    __tablename__ = "document_chunks"

    id: str
    document_id: int
    title: str
    body: str
    vector: Vector[3]


class ArtifactModel(VectorModel):
    __tablename__ = "artifact_vectors"

    artifact_id: Key[str]
    artifact_type: str
    exists_on_disk: bool
    embedding: Vector[3]


class TenantVector(VectorModel):
    __tablename__ = "tenant_vectors"

    id: str
    tenant_id: Tenant[str] | None = None
    vector: Vector[2]


class FakeModelNoDim:
    @classmethod
    def resolve_tablename(cls) -> str:
        return "nodim_vectors"

    @classmethod
    def get_embedding_dimension(cls) -> int:
        return 0


class AutoEmbedModel(VectorModel):
    __tablename__ = "auto_embed_vectors"

    id: Key[str]
    workspace_id: Tenant[str]
    body: Embed[Literal["semantic"]]
    vector: Vector[3] | None = None


class SearchableModel(VectorModel):
    __tablename__ = "searchable_vectors"
    __vector__ = {
        "fts": {
            "field": "body",
            "fuzziness": 1,
            "max_expansions": 25,
            "index": {"language": "English", "stem": False},
        }
    }

    id: str
    body: str
    vector: Vector[3]


class FilteredModel(VectorModel):
    __tablename__ = "filtered_vectors"
    __vector__ = {"filter_indexes": {"tenant_id": "bitmap", "generation": "btree"}}

    id: Key[str]
    tenant_id: Tenant[str]
    generation: int
    vector: Vector[3]


class TenantReconciledModel(VectorModel):
    __tablename__ = "tenant_reconciled_vectors"

    id: Key[str]
    tenant_id: Tenant[str]
    workspace_id: Scope[str]
    revision: Revision[str]
    body: Embed[Literal["semantic"]]
    vector: Vector[3]


TEST_EMBEDDING = EmbeddingIdentity(
    provider="test",
    model="semantic-test",
    revision="1",
    dimensions=3,
)


class _StubEmbeddings:
    """Embedding runtime double: one provider named "semantic" that records its calls."""

    names = frozenset({"semantic"})

    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str], str]] = []

    def identity(self, name: str) -> EmbeddingIdentity:
        assert name == "semantic"
        return TEST_EMBEDDING

    async def embed(self, name: str, texts, *, role: str) -> list[list[float]]:
        self.calls.append((name, list(texts), role))
        return [[0.1, 0.2, 0.3] for _ in texts]


_EMBEDDINGS = _StubEmbeddings()


def _compatible_info(model_cls: type[VectorModel]) -> IndexInfo:
    embedding = TEST_EMBEDDING if model_cls.get_embedding_name() is not None else None
    identity = vector_schema_identity(model_cls, embedding)
    vector_field = model_cls.get_embedding_field()
    declared = {
        name
        for name in model_cls.__fields__
        if name not in {"created_at", "updated_at", vector_field}
    }
    field_types: dict[str, str] = {"id": "str"}
    for name in declared:
        type_name = str(model_cls.__fields__[name].get("python_type", "str")).lower()
        if "bool" in type_name:
            field_types[name] = "bool"
        elif "int" in type_name:
            field_types[name] = "int"
        elif "float" in type_name:
            field_types[name] = "float"
        else:
            field_types[name] = "str"
    field_types[vector_field] = f"vector<float32,{model_cls.get_embedding_dimension()}>"
    config = {
        "schema_fingerprint": identity.fingerprint,
        "actual_vector_field": vector_field,
        "actual_field_names": sorted(declared | {"id", vector_field}),
        "actual_field_types": field_types,
    }
    if embedding is not None:
        config["embedding_fingerprint"] = embedding.fingerprint
    return IndexInfo(
        name=model_cls.resolve_tablename(),
        dimension=model_cls.get_embedding_dimension(),
        metric=vector_metric(model_cls),
        config=config,
    )


# ---------------------------------------------------------------------------
# VectorSync — mutation primitives
# ---------------------------------------------------------------------------


class TestVectorSyncBackendProperty:
    """VectorSync.backend returns the bound backend."""

    def test_returns_backend(self):
        backend = MagicMock(spec=VectorBackend)
        sync = VectorSync(backend, _EMBEDDINGS)
        assert sync.backend is backend


class TestVectorSyncEnsureSchema:
    """VectorSync.ensure_schema — index creation on demand."""

    async def test_creates_index_when_missing(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.get_index_info.side_effect = VectorIndexNotFoundError("missing")
        sync = VectorSync(backend, _EMBEDDINGS)

        await sync.ensure_schema(FakeModel)

        backend.get_index_info.assert_awaited_once_with("fake_vectors")
        call = backend.create_index.await_args.kwargs
        assert call["name"] == "fake_vectors"
        assert call["dimension"] == 384
        assert call["metric"] == "cosine"
        assert call["vector_column"] == "vector"
        assert len(call["schema_fingerprint"]) == 64

    async def test_skips_creation_when_exists(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.get_index_info.return_value = _compatible_info(FakeModel)
        sync = VectorSync(backend, _EMBEDDINGS)

        await sync.ensure_schema(FakeModel)

        backend.get_index_info.assert_awaited_once_with("fake_vectors")
        backend.create_index.assert_not_awaited()

    async def test_raises_when_model_has_no_dimension(self):
        backend = AsyncMock(spec=VectorBackend)
        sync = VectorSync(backend, _EMBEDDINGS)

        with pytest.raises(VectorError, match="no vector dimension"):
            await sync.ensure_schema(FakeModelNoDim)

        backend.get_index_info.assert_not_awaited()
        backend.create_index.assert_not_awaited()

    async def test_passes_config_to_create_index(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.get_index_info.side_effect = VectorIndexNotFoundError("missing")
        sync = VectorSync(backend, _EMBEDDINGS)

        await sync.ensure_schema(FakeModel, metric="cosine", max_connections=16)

        call = backend.create_index.await_args.kwargs
        assert call["metric"] == "cosine"
        assert call["max_connections"] == 16

    async def test_passes_declared_schema_fields_and_upsert_key(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.get_index_info.side_effect = VectorIndexNotFoundError("missing")
        sync = VectorSync(backend, _EMBEDDINGS)

        await sync.ensure_schema(ArtifactModel)

        call = backend.create_index.await_args.kwargs
        assert call["name"] == "artifact_vectors"
        assert call["dimension"] == 3
        assert call["metric"] == "cosine"
        assert call["vector_column"] == "embedding"
        assert call["upsert_key"] == "artifact_id"
        assert call["schema_fields"] == [
            {"name": "artifact_id", "type": "str"},
            {"name": "artifact_type", "type": "str"},
            {"name": "exists_on_disk", "type": "bool"},
        ]

    async def test_ensures_declared_fts_index_after_table_creation(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.get_index_info.side_effect = VectorIndexNotFoundError("missing")
        sync = VectorSync(backend, _EMBEDDINGS)

        await sync.ensure_schema(SearchableModel)

        backend.ensure_fts_index.assert_awaited_once_with(
            index_name="searchable_vectors",
            field="body",
            language="English",
            stem=False,
        )

    async def test_ensures_declared_fts_index_for_existing_table(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.get_index_info.return_value = _compatible_info(SearchableModel)
        sync = VectorSync(backend, _EMBEDDINGS)

        await sync.ensure_schema(SearchableModel)

        backend.create_index.assert_not_awaited()
        backend.ensure_fts_index.assert_awaited_once_with(
            index_name="searchable_vectors",
            field="body",
            language="English",
            stem=False,
        )

    async def test_ensures_declared_filter_indexes_after_table_creation(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.get_index_info.side_effect = VectorIndexNotFoundError("missing")
        sync = VectorSync(backend, _EMBEDDINGS)

        await sync.ensure_schema(FilteredModel)

        backend.ensure_filter_indexes.assert_awaited_once_with(
            index_name="filtered_vectors",
            indexes={"tenant_id": "bitmap", "generation": "btree"},
        )

    async def test_ensures_declared_filter_indexes_for_existing_table(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.get_index_info.return_value = _compatible_info(FilteredModel)
        sync = VectorSync(backend, _EMBEDDINGS)

        await sync.ensure_schema(FilteredModel)

        backend.create_index.assert_not_awaited()
        backend.ensure_filter_indexes.assert_awaited_once_with(
            index_name="filtered_vectors",
            indexes={"tenant_id": "bitmap", "generation": "btree"},
        )

    async def test_a_model_without_filter_indexes_asks_for_none(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.get_index_info.side_effect = VectorIndexNotFoundError("missing")
        sync = VectorSync(backend, _EMBEDDINGS)

        await sync.ensure_schema(FakeModel)

        backend.ensure_filter_indexes.assert_not_awaited()

    def test_filter_indexes_are_not_part_of_the_schema_identity(self):
        class Unindexed(VectorModel):
            __tablename__ = "filtered_vectors"

            id: Key[str]
            tenant_id: Tenant[str]
            generation: int
            vector: Vector[3]

        indexed = vector_schema_identity(FilteredModel, None)
        assert indexed.fingerprint == vector_schema_identity(Unindexed, None).fingerprint


class TestVectorSyncUpsert:
    """VectorSync.upsert delegates to backend."""

    async def test_upserts_vectors(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.upsert_vectors.return_value = 3
        sync = VectorSync(backend, _EMBEDDINGS)

        vectors = [[0.1, 0.2], [0.3, 0.4], [0.5, 0.6]]
        count = await sync.upsert("my_index", vectors=vectors)

        assert count == 3
        backend.upsert_vectors.assert_awaited_once_with(
            index_name="my_index", vectors=vectors, metadata=None
        )

    async def test_upserts_with_metadata(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.upsert_vectors.return_value = 2
        sync = VectorSync(backend, _EMBEDDINGS)

        vectors = [[1.0], [2.0]]
        metadata = [{"key": "a"}, {"key": "b"}]
        count = await sync.upsert("my_index", vectors=vectors, metadata=metadata)

        assert count == 2
        backend.upsert_vectors.assert_awaited_once_with(
            index_name="my_index", vectors=vectors, metadata=metadata
        )

    async def test_raises_index_not_found(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.upsert_vectors.side_effect = VectorIndexNotFoundError("bad_idx")
        sync = VectorSync(backend, _EMBEDDINGS)

        with pytest.raises(VectorIndexNotFoundError, match="bad_idx"):
            await sync.upsert("bad_idx", vectors=[[0.1]])

    async def test_raises_dimension_mismatch(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.upsert_vectors.side_effect = VectorDimensionMismatchError(expected=384, got=512)
        sync = VectorSync(backend, _EMBEDDINGS)

        with pytest.raises(VectorDimensionMismatchError):
            await sync.upsert("idx", vectors=[[0.1] * 512])


class TestVectorSyncModelSession:
    async def test_add_accepts_vectormodel_instance(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.get_index_info.side_effect = VectorIndexNotFoundError("missing")
        backend.upsert_vectors.return_value = 1
        sync = VectorSync(backend, _EMBEDDINGS)

        chunk = DocumentChunk(
            id="doc-1",
            document_id=1,
            title="Hello",
            body="World",
            vector=[0.1, 0.2, 0.3],
        )

        count = await sync.add(chunk)

        assert count == 1
        backend.create_index.assert_awaited_once()
        backend.upsert_vectors.assert_awaited_once_with(
            index_name="document_chunks",
            vectors=[
                {
                    "id": "doc-1",
                    "document_id": 1,
                    "title": "Hello",
                    "body": "World",
                    "vector": [0.1, 0.2, 0.3],
                }
            ],
            metadata=None,
        )

    async def test_add_all_groups_by_model_type(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.get_index_info.return_value = _compatible_info(DocumentChunk)
        backend.upsert_vectors.return_value = 2
        sync = VectorSync(backend, _EMBEDDINGS)

        count = await sync.add_all(
            [
                DocumentChunk(id="1", document_id=1, title="A", body="B", vector=[0.1, 0.2, 0.3]),
                DocumentChunk(id="2", document_id=2, title="C", body="D", vector=[0.4, 0.5, 0.6]),
            ]
        )

        assert count == 2
        backend.upsert_vectors.assert_awaited_once()
        rows = backend.upsert_vectors.await_args.kwargs["vectors"]
        assert [row["id"] for row in rows] == ["1", "2"]

    async def test_add_rejects_missing_vector_field(self):
        backend = AsyncMock(spec=VectorBackend)
        sync = VectorSync(backend, _EMBEDDINGS)
        chunk = DocumentChunk(id="1", document_id=1, title="A", body="B")

        with pytest.raises(VectorError, match="vector field 'vector'"):
            await sync.add(chunk)

    async def test_delete_model_instance_uses_model_table(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.delete_vectors.return_value = 1
        sync = VectorSync(backend, _EMBEDDINGS)
        chunk = DocumentChunk(
            id="doc-1", document_id=1, title="A", body="B", vector=[0.1, 0.2, 0.3]
        )

        count = await sync.delete(chunk)

        assert count == 1
        backend.delete_vectors.assert_awaited_once_with(
            index_name="document_chunks",
            ids=["doc-1"],
            filters=None,
        )

    async def test_tenant_mutations_inject_scope_and_reject_overrides(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.get_index_info.return_value = _compatible_info(TenantVector)
        backend.upsert_vectors.return_value = 1
        backend.delete_vectors.return_value = 1
        sync = VectorSync(backend, _EMBEDDINGS)
        own = TenantVector(id="own", vector=[0.1, 0.2])
        foreign = TenantVector(
            id="foreign",
            tenant_id="tenant-b",
            vector=[0.3, 0.4],
        )

        with tenant_scope("tenant-a"):
            assert await sync.add(own) == 1
            assert own.tenant_id == "tenant-a"
            with pytest.raises(VectorError, match="tenant"):
                await sync.add(foreign)
            with pytest.raises(VectorError, match="tenant"):
                await sync.delete(foreign)
            assert await sync.delete(own) == 1

        row = backend.upsert_vectors.await_args.kwargs["vectors"][0]
        assert row["tenant_id"] == "tenant-a"

    async def test_tenant_model_mutation_requires_trusted_tenant_context(self):
        backend = AsyncMock(spec=VectorBackend)
        sync = VectorSync(backend, _EMBEDDINGS)

        with pytest.raises(VectorError, match="trusted tenant"):
            await sync.add(TenantVector(id="unscoped", vector=[0.1, 0.2]))
        with pytest.raises(VectorError, match="trusted tenant"):
            await sync.delete(TenantVector(id="unscoped", vector=[0.1, 0.2]))
        with pytest.raises(VectorError, match="trusted tenant"):
            await sync.delete(TenantVector, ids=["foreign"])

        backend.upsert_vectors.assert_not_awaited()
        backend.delete_vectors.assert_not_awaited()

    async def test_trusted_tenant_rejects_untyped_raw_mutations(self):
        sync = VectorSync(AsyncMock(spec=VectorBackend))

        with tenant_scope("tenant-a"):
            with pytest.raises(VectorError, match="tenant"):
                await sync.upsert("tenant_vectors", vectors=[[0.1, 0.2]])
            with pytest.raises(VectorError, match="tenant"):
                await sync.delete("tenant_vectors", ids=["foreign"])
            with pytest.raises(VectorError, match="tenant"):
                await sync.reindex(TenantVector)

    async def test_tenant_vector_identity_prevents_same_id_overwrite_and_delete(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.get_index_info.return_value = _compatible_info(TenantVector)
        backend.upsert_vectors.return_value = 1
        backend.delete_vectors.return_value = 1
        sync = VectorSync(backend, _EMBEDDINGS)

        with tenant_scope("tenant-a"):
            tenant_a = TenantVector(id="shared", vector=[0.1, 0.2])
            await sync.add(tenant_a)
            await sync.delete(tenant_a)
        with tenant_scope("tenant-b"):
            tenant_b = TenantVector(id="shared", vector=[0.3, 0.4])
            await sync.add(tenant_b)
            await sync.delete(tenant_b)

        tenant_a_row = backend.upsert_vectors.await_args_list[0].kwargs["vectors"][0]
        tenant_b_row = backend.upsert_vectors.await_args_list[1].kwargs["vectors"][0]
        tenant_a_delete = backend.delete_vectors.await_args_list[0].kwargs["ids"][0]
        tenant_b_delete = backend.delete_vectors.await_args_list[1].kwargs["ids"][0]
        assert tenant_a_row["id"] != tenant_b_row["id"]
        assert tenant_a_delete == tenant_a_row["id"]
        assert tenant_b_delete == tenant_b_row["id"]

    async def test_add_refreshes_declared_fts_index_after_upsert(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.get_index_info.return_value = _compatible_info(SearchableModel)
        backend.upsert_vectors.return_value = 1
        sync = VectorSync(backend, _EMBEDDINGS)

        await sync.add(
            SearchableModel(
                id="doc-1",
                body="stackemic vector guide",
                vector=[0.1, 0.2, 0.3],
            )
        )

        backend.optimize_index.assert_awaited_once_with("searchable_vectors")
        assert (
            backend.upsert_vectors.await_count,
            backend.optimize_index.await_count,
        ) == (1, 1)


class TestVectorSyncAutoEmbedding:
    """VectorSync.add() auto-embeds text when model declares Embed field."""

    @pytest.fixture(autouse=True)
    def _reset_calls(self):
        _EMBEDDINGS.calls.clear()

    async def test_add_all_embeds_every_text_only_row_in_one_document_call(self):
        backend = AsyncMock()
        backend.get_index_info.side_effect = VectorIndexNotFoundError("missing")
        backend.upsert_vectors.return_value = 5
        sync = VectorSync(backend, _EMBEDDINGS)
        rows = [
            AutoEmbedModel(id=f"ae-{i}", workspace_id="ws-1", body=f"text {i}") for i in range(5)
        ]

        with tenant_scope("ws-1"):
            assert await sync.add_all(rows) == 5

        assert _EMBEDDINGS.calls == [("semantic", [f"text {i}" for i in range(5)], "document")]

    async def test_text_without_a_runtime_is_rejected(self):
        backend = AsyncMock()
        sync = VectorSync(backend)

        with tenant_scope("ws-1"), pytest.raises(VectorError, match="embeddings="):
            await sync.add(AutoEmbedModel(id="ae-9", workspace_id="ws-1", body="text"))

    async def test_auto_embeds_from_text_field(self):
        backend = AsyncMock()
        backend.get_index_info.side_effect = VectorIndexNotFoundError("missing")
        backend.upsert_vectors.return_value = 1
        sync = VectorSync(backend, _EMBEDDINGS)

        instance = AutoEmbedModel(
            id="ae-1",
            workspace_id="ws-1",
            body="some text to embed",
        )

        with tenant_scope("ws-1"):
            count = await sync.add(instance)

        assert count == 1
        assert _EMBEDDINGS.calls[-1] == ("semantic", ["some text to embed"], "document")
        backend.create_index.assert_awaited_once()
        backend.upsert_vectors.assert_awaited_once()

    async def test_explicit_vector_skips_auto_embedding(self):
        backend = AsyncMock()
        backend.get_index_info.side_effect = VectorIndexNotFoundError("missing")
        backend.upsert_vectors.return_value = 1
        sync = VectorSync(backend, _EMBEDDINGS)

        instance = AutoEmbedModel(
            id="ae-2",
            workspace_id="ws-1",
            body="some text",
            vector=[0.9, 0.8, 0.7],
        )

        with tenant_scope("ws-1"):
            count = await sync.add(instance)

        assert count == 1
        assert _EMBEDDINGS.calls == []
        backend.upsert_vectors.assert_awaited_once()

    async def test_raises_missing_vector_when_no_embed(self):
        backend = AsyncMock()
        sync = VectorSync(backend, _EMBEDDINGS)
        chunk = DocumentChunk(id="1", document_id=1, title="A", body="B")

        with pytest.raises(VectorError, match="vector field 'vector'"):
            await sync.add(chunk)


class TestVectorSyncReconcile:
    async def test_reconciliation_scans_every_page_on_one_snapshot(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.get_index_info.return_value = _compatible_info(TenantReconciledModel)
        backend.scan_rows.side_effect = [
            ScanPage(
                items=[{"id": "old-1", "revision": "rev-old"}],
                next_cursor="page-2",
                snapshot="17",
            ),
            ScanPage(
                items=[{"id": "old-2", "revision": "rev-old"}],
                next_cursor=None,
                snapshot="17",
            ),
        ]
        backend.delete_vectors.return_value = 2
        sync = VectorSync(backend, _EMBEDDINGS)

        with tenant_scope("tenant-a"):
            result = await sync.reconcile(
                TenantReconciledModel,
                scope={"workspace_id": "workspace-1"},
                revision="rev-new",
                rows=[],
            )

        assert result.deleted == 2
        assert backend.scan_rows.await_args_list[1].kwargs == {
            "filters": {"workspace_id": "workspace-1", "tenant_id": "tenant-a"},
            "fields": ["id", "revision"],
            "page_size": 1_000,
            "cursor": "page-2",
            "snapshot": "17",
        }
        backend.delete_vectors.assert_awaited_once_with(
            index_name="tenant_reconciled_vectors",
            ids=["old-1", "old-2"],
            filters={"tenant_id": "tenant-a"},
        )

    async def test_empty_scope_is_already_reconciled_without_writes(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.get_index_info.return_value = _compatible_info(TenantReconciledModel)
        backend.scan_rows.return_value = ScanPage(items=[], next_cursor=None, snapshot="1")
        sync = VectorSync(backend, _EMBEDDINGS)

        with tenant_scope("tenant-a"):
            result = await sync.reconcile(
                TenantReconciledModel,
                scope={"workspace_id": "workspace-1"},
                revision="rev-empty",
                rows=[],
            )

        assert result == ReconcileResult(
            revision="rev-empty",
            upserted=0,
            deleted=0,
            unchanged=True,
        )
        backend.upsert_vectors.assert_not_awaited()
        backend.delete_vectors.assert_not_awaited()

    async def test_tenant_scope_uses_stored_identity_and_tenant_filter(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.get_index_info.return_value = _compatible_info(TenantReconciledModel)
        backend.scan_rows.return_value = ScanPage(
            items=[
                {
                    "id": qualify_tenant_identity("tenant-a", "chunk-1"),
                    "revision": "rev-1",
                }
            ],
            next_cursor=None,
            snapshot="1",
        )
        sync = VectorSync(backend, _EMBEDDINGS)

        with tenant_scope("tenant-a"):
            result = await sync.reconcile(
                TenantReconciledModel,
                scope={"workspace_id": "workspace-1"},
                revision="rev-1",
                rows=[
                    TenantReconciledModel(
                        id="chunk-1",
                        tenant_id="tenant-a",
                        workspace_id="workspace-1",
                        revision="rev-1",
                        body="unchanged",
                        vector=[0.1, 0.2, 0.3],
                    )
                ],
            )

        assert result.unchanged is True
        backend.scan_rows.assert_awaited_once_with(
            "tenant_reconciled_vectors",
            filters={"workspace_id": "workspace-1", "tenant_id": "tenant-a"},
            fields=["id", "revision"],
            page_size=1_000,
            cursor=None,
            snapshot=None,
        )
        backend.upsert_vectors.assert_not_awaited()
        backend.delete_vectors.assert_not_awaited()


class TestVectorSyncTenantBulkDelete:
    """A tenant-scoped model deletes many of its own rows in one backend call."""

    async def test_class_with_ids_qualifies_every_id_and_scopes_the_backend_call(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.delete_vectors.return_value = 2
        sync = VectorSync(backend, _EMBEDDINGS)

        with tenant_scope("tenant-a"):
            count = await sync.delete(TenantVector, ids=["one", "two"])

        assert count == 2
        backend.delete_vectors.assert_awaited_once_with(
            index_name="tenant_vectors",
            ids=[
                qualify_tenant_identity("tenant-a", "one"),
                qualify_tenant_identity("tenant-a", "two"),
            ],
            filters={"tenant_id": "tenant-a"},
        )

    async def test_the_same_raw_ids_name_different_stored_rows_for_two_tenants(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.delete_vectors.return_value = 1
        sync = VectorSync(backend, _EMBEDDINGS)

        with tenant_scope("tenant-a"):
            await sync.delete(TenantVector, ids=["shared"])
        with tenant_scope("tenant-b"):
            await sync.delete(TenantVector, ids=["shared"])

        first, second = backend.delete_vectors.await_args_list
        assert first.kwargs["ids"] != second.kwargs["ids"]
        assert first.kwargs["filters"] == {"tenant_id": "tenant-a"}
        assert second.kwargs["filters"] == {"tenant_id": "tenant-b"}

    async def test_an_instance_delete_is_scoped_to_the_tenant(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.delete_vectors.return_value = 1
        sync = VectorSync(backend, _EMBEDDINGS)

        with tenant_scope("tenant-a"):
            await sync.delete(TenantVector(id="one", vector=[0.1, 0.2]))

        assert backend.delete_vectors.await_args.kwargs["filters"] == {"tenant_id": "tenant-a"}

    async def test_empty_ids_delete_nothing_and_make_no_backend_call(self):
        backend = AsyncMock(spec=VectorBackend)
        sync = VectorSync(backend, _EMBEDDINGS)

        with tenant_scope("tenant-a"):
            assert await sync.delete(TenantVector, ids=[]) == 0
        assert await sync.delete("my_index", ids=[]) == 0

        backend.delete_vectors.assert_not_awaited()

    async def test_a_tenant_scoped_class_is_refused_outside_a_tenant_context(self):
        backend = AsyncMock(spec=VectorBackend)
        sync = VectorSync(backend, _EMBEDDINGS)

        with pytest.raises(VectorError, match="trusted tenant"):
            await sync.delete(TenantVector, ids=["one"])

        backend.delete_vectors.assert_not_awaited()

    async def test_a_model_without_a_tenant_key_is_refused_in_a_tenant_context(self):
        backend = AsyncMock(spec=VectorBackend)
        sync = VectorSync(backend, _EMBEDDINGS)

        with tenant_scope("tenant-a"):
            with pytest.raises(VectorError, match="Raw vector delete is forbidden"):
                await sync.delete(FakeModel, ids=["one"])

        backend.delete_vectors.assert_not_awaited()

    async def test_ids_are_required_when_deleting_by_class(self):
        sync = VectorSync(AsyncMock(spec=VectorBackend))

        with tenant_scope("tenant-a"):
            with pytest.raises(TypeError, match="ids are required"):
                await sync.delete(TenantVector)


class TestVectorSyncDelete:
    """VectorSync.delete delegates to backend."""

    async def test_deletes_by_ids(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.delete_vectors.return_value = 2
        sync = VectorSync(backend, _EMBEDDINGS)

        count = await sync.delete("my_index", ids=["a", "b"])

        assert count == 2
        backend.delete_vectors.assert_awaited_once_with(
            index_name="my_index", ids=["a", "b"], filters=None
        )

    async def test_raises_index_not_found(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.delete_vectors.side_effect = VectorIndexNotFoundError("gone")
        sync = VectorSync(backend, _EMBEDDINGS)

        with pytest.raises(VectorIndexNotFoundError, match="gone"):
            await sync.delete("gone", ids=["x"])


class TestVectorSyncOptimize:
    """VectorSync.optimize compacts one index and keeps versions for a chosen time."""

    async def test_compacts_the_table_of_the_model(self):
        backend = AsyncMock(spec=VectorBackend)
        sync = VectorSync(backend, _EMBEDDINGS)

        await sync.optimize(FakeModel)

        backend.optimize_index.assert_awaited_once_with("fake_vectors", cleanup_older_than=None)

    async def test_passes_the_retention_to_the_backend(self):
        backend = AsyncMock(spec=VectorBackend)
        sync = VectorSync(backend, _EMBEDDINGS)

        await sync.optimize(FakeModel, cleanup_older_than=timedelta(hours=2))

        backend.optimize_index.assert_awaited_once_with(
            "fake_vectors", cleanup_older_than=timedelta(hours=2)
        )

    async def test_a_tenant_scoped_model_is_refused_in_a_tenant_context(self):
        backend = AsyncMock(spec=VectorBackend)
        sync = VectorSync(backend, _EMBEDDINGS)

        with tenant_scope("tenant-a"):
            with pytest.raises(VectorError, match="cannot be optimized from a tenant"):
                await sync.optimize(TenantVector)

        backend.optimize_index.assert_not_awaited()

    async def test_a_tenant_scoped_model_is_optimized_outside_a_tenant_context(self):
        backend = AsyncMock(spec=VectorBackend)
        sync = VectorSync(backend, _EMBEDDINGS)

        await sync.optimize(TenantVector)

        backend.optimize_index.assert_awaited_once_with("tenant_vectors", cleanup_older_than=None)

    async def test_a_model_class_is_required(self):
        sync = VectorSync(AsyncMock(spec=VectorBackend))

        with pytest.raises(TypeError, match="VectorModel class"):
            await sync.optimize("fake_vectors")

    async def test_the_proxy_forwards_to_the_bound_backend(self):
        backend = AsyncMock(spec=VectorBackend)
        with Vectors.use(backend):
            await Vectors.optimize(FakeModel, cleanup_older_than=timedelta(minutes=5))

        backend.optimize_index.assert_awaited_once_with(
            "fake_vectors", cleanup_older_than=timedelta(minutes=5)
        )


class TestVectorSyncFilterIndexMaintenance:
    """Optimize and reindex keep the declared filter indexes of a model."""

    async def test_optimize_ensures_the_filter_indexes_before_compaction(self):
        backend = AsyncMock(spec=VectorBackend)
        sync = VectorSync(backend)

        await sync.optimize(FilteredModel)

        assert [name for name, *_ in backend.mock_calls] == [
            "ensure_filter_indexes",
            "optimize_index",
        ]
        backend.ensure_filter_indexes.assert_awaited_once_with(
            index_name="filtered_vectors",
            indexes={"tenant_id": "bitmap", "generation": "btree"},
        )

    async def test_reindex_ensures_the_filter_indexes_of_the_new_table(self):
        class GlobalFiltered(VectorModel):
            __tablename__ = "global_filtered_vectors"
            __vector__ = {"filter_indexes": {"kind": "bitmap"}}

            id: Key[str]
            kind: str
            vector: Vector[3]

        backend = AsyncMock(spec=VectorBackend)
        sync = VectorSync(backend)

        await sync.reindex(GlobalFiltered)

        backend.ensure_filter_indexes.assert_awaited_once_with(
            index_name="global_filtered_vectors", indexes={"kind": "bitmap"}
        )


class TestVectorSyncReindex:
    """VectorSync.reindex — drop and recreate."""

    async def test_drops_and_creates(self):
        backend = AsyncMock(spec=VectorBackend)
        sync = VectorSync(backend, _EMBEDDINGS)

        await sync.reindex(FakeModel)

        backend.delete_index.assert_awaited_once_with("fake_vectors")
        call = backend.create_index.await_args.kwargs
        assert call["name"] == "fake_vectors"
        assert call["metric"] == "cosine"
        assert len(call["schema_fingerprint"]) == 64

    async def test_silent_when_no_existing_index(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.delete_index.side_effect = VectorIndexNotFoundError("gone")
        sync = VectorSync(backend, _EMBEDDINGS)

        await sync.reindex(FakeModel)

        backend.delete_index.assert_awaited_once_with("fake_vectors")
        call = backend.create_index.await_args.kwargs
        assert call["name"] == "fake_vectors"
        assert call["metric"] == "cosine"

    async def test_rejects_metric_override(self):
        backend = AsyncMock(spec=VectorBackend)
        sync = VectorSync(backend, _EMBEDDINGS)

        with pytest.raises(VectorError, match="runtime override"):
            await sync.reindex(FakeModel, metric="l2")

    async def test_raises_when_model_has_no_dimension(self):
        backend = AsyncMock(spec=VectorBackend)
        sync = VectorSync(backend, _EMBEDDINGS)

        with pytest.raises(VectorError, match="no vector dimension"):
            await sync.reindex(FakeModelNoDim)

        backend.delete_index.assert_not_awaited()
        backend.create_index.assert_not_awaited()

    async def test_recreates_declared_fts_index(self):
        backend = AsyncMock(spec=VectorBackend)
        sync = VectorSync(backend, _EMBEDDINGS)

        await sync.reindex(SearchableModel)

        backend.ensure_fts_index.assert_awaited_once_with(
            index_name="searchable_vectors",
            field="body",
            language="English",
            stem=False,
        )


class TestVectorSyncHealth:
    """VectorSync.health — backend status check."""

    async def test_returns_ok_with_count(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.list_indexes.return_value = ["a", "b", "c"]
        sync = VectorSync(backend, _EMBEDDINGS)

        result = await sync.health()

        assert result == {"status": "ok", "index_count": 3}
        backend.list_indexes.assert_awaited_once()

    async def test_returns_error_on_failure(self):
        backend = AsyncMock(spec=VectorBackend)
        backend.list_indexes.side_effect = VectorError("connection failed")
        sync = VectorSync(backend, _EMBEDDINGS)

        result = await sync.health()

        assert result == {"status": "error", "detail": "connection failed"}
        backend.list_indexes.assert_awaited_once()


# ---------------------------------------------------------------------------
# Vectors proxy — sync / query property wiring
# ---------------------------------------------------------------------------


class TestVectorsProxySyncWiring:
    """Vectors.sync creates VectorSync bound to the current backend."""

    def setup_method(self):
        Vectors.clear()

    def teardown_method(self):
        Vectors.clear()

    def test_sync_creates_vector_sync(self):
        backend = MagicMock(spec=VectorBackend)
        Vectors.bind(backend)
        sync = Vectors.sync
        assert isinstance(sync, VectorSync)
        assert sync.backend is backend

    async def test_sync_operation_raises_when_unbound(self):
        Vectors.clear()
        sync = Vectors.sync
        with pytest.raises(RuntimeError, match="No Vectors backend bound"):
            await sync.health()

    def test_sync_uses_context_bound_backend(self):
        backend = MagicMock(spec=VectorBackend)
        with Vectors.use(backend):
            sync = Vectors.sync
            assert sync.backend is backend

    def test_sync_returns_new_instance_each_access(self):
        backend = MagicMock(spec=VectorBackend)
        Vectors.bind(backend)
        s1 = Vectors.sync
        s2 = Vectors.sync
        assert s1 is not s2
        assert s1.backend is s2.backend


class TestVectorsProxyQueryWiring:
    """Vectors.query returns VectorQuery class."""

    def setup_method(self):
        Vectors.clear()

    def teardown_method(self):
        Vectors.clear()

    def test_query_returns_vector_query_class(self):
        assert Vectors.query is VectorQuery

    def test_query_works_without_backend(self):
        Vectors.clear()
        assert Vectors.query is VectorQuery


# ---------------------------------------------------------------------------
# Vectors proxy — get() dual mode
# ---------------------------------------------------------------------------


class TestVectorsGetDualMode:
    """Vectors.get() dual-mode: no-arg returns backend, with-arg delegates."""

    def setup_method(self):
        Vectors.clear()

    def teardown_method(self):
        Vectors.clear()

    def test_get_no_args_returns_backend(self):
        backend = MagicMock(spec=VectorBackend)
        Vectors.bind(backend)
        assert Vectors.get() is backend

    def test_get_no_args_returns_none_when_unbound(self):
        Vectors.clear()
        assert Vectors.get() is None

    def test_get_with_args_delegates_to_backend(self):
        backend = MagicMock()
        backend.get.return_value = {"foo": "bar"}
        Vectors.bind(backend)
        result = Vectors.get("some_key")
        assert result == {"foo": "bar"}
        backend.get.assert_called_once_with("some_key")

    def test_get_with_args_raises_when_unbound(self):
        Vectors.clear()
        with pytest.raises(RuntimeError, match="No Vectors backend bound"):
            Vectors.get("key")

    def test_get_with_args_raises_when_backend_has_no_get(self):
        backend = MagicMock(spec=VectorBackend)
        Vectors.bind(backend)
        with pytest.raises(AttributeError, match="no callable get"):
            Vectors.get("key")


# ---------------------------------------------------------------------------
# Export surface
# ---------------------------------------------------------------------------


class TestExportSurface:
    """VectorSync and Vectors are exported from stackemic.vectors."""

    def test_vector_sync_exported(self):
        from stackemic.vectors import VectorSync as VS

        assert VS is VectorSync

    def test_vectors_exported(self):
        from stackemic.vectors import Vectors as V

        assert V is Vectors
