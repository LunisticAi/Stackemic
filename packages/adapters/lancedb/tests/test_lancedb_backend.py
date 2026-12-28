from __future__ import annotations

import asyncio
import builtins
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, call, patch

import pyarrow as pa
import pytest
from stackemic import tenant_scope
from stackemic.adapters.lancedb.backend import (
    LanceDBVectorBackend,
    _LazyLanceDB,
)
from stackemic.core.identity.tenancy import qualify_tenant_identity
from stackemic.vectors.backend import (
    VectorBackend,
    VectorDimensionMismatchError,
    VectorError,
    VectorIndexNotFoundError,
)
from stackemic.vectors.model import Key, Tenant, Vector, VectorModel
from stackemic.vectors.query import VectorQuery
from stackemic.vectors.results import IndexInfo
from stackemic.vectors.sync import VectorSync


def _executed_merge_rows(chain: MagicMock) -> list[dict[str, Any]]:
    return [row for batch in chain.execute.call_args[0][0] for row in batch.to_pylist()]


def _vector_schema(fields: list[pa.Field], **metadata: str) -> pa.Schema:
    return pa.schema(fields).with_metadata({"metric": "cosine", **metadata})


def _db_without_tables(*present: str) -> MagicMock:
    """A database whose ``open_table`` fails for a table that is not in ``present``."""

    db = MagicMock()
    db.list_tables.return_value = SimpleNamespace(tables=list(present), page_token=None)

    def open_table(name: str) -> MagicMock:
        if name not in present:
            raise ValueError(f"Table '{name}' was not found")
        return MagicMock()

    db.open_table.side_effect = open_table
    return db


class FakeSearchBuilder:
    def __init__(self, rows):
        self.rows = rows
        self.where_clause = None
        self.selected_fields = None
        self.limit_count = None

    def where(self, clause):
        self.where_clause = clause
        return self

    def select(self, fields):
        self.selected_fields = fields
        return self

    def limit(self, count):
        self.limit_count = count
        return self

    def offset(self, count):
        self.offset_count = count
        return self

    def distance_type(self, metric):
        self.metric = metric
        return self

    def vector(self, vector):
        return self

    def text(self, text):
        return self

    def to_list(self):
        return self.rows


class EmbeddingDoc(VectorModel):
    __tablename__ = "embedding_docs"

    id: str
    kind: str
    text: str
    embedding: Vector[2]


class ArtifactVector(VectorModel):
    __tablename__ = "artifact_vectors"

    artifact_id: Key[str]
    artifact_type: str
    exists_on_disk: bool
    embedding: Vector[3]


class TenantEmbeddingDoc(VectorModel):
    __tablename__ = "tenant_embedding_docs"

    id: str
    tenant_id: Tenant[str]
    text: str
    embedding: Vector[2]


class SearchableDoc(VectorModel):
    __tablename__ = "searchable_docs"
    __vector__ = {
        "fts": {
            "field": "text",
            "fuzziness": 1,
            "index": {"stem": False},
        }
    }

    id: str
    text: str
    embedding: Vector[2]


class TestLazyLanceDB:
    """Deferred lancedb import — module loads without lancedb installed."""

    def test_module_starts_unresolved(self) -> None:
        with patch.object(_LazyLanceDB, "_module", None):
            assert _LazyLanceDB._module is None

    def test_import_backend_does_not_trigger_lancedb_import(self) -> None:
        with patch.object(_LazyLanceDB, "_module", None):
            from stackemic.adapters.lancedb.backend import _LazyLanceDB as L

            assert L._module is None

    def test_resolve_caches_module(self) -> None:
        fake_module = MagicMock()

        def fake_import(name, *args, **kwargs):
            if name == "lancedb":
                return fake_module
            return builtins.__import__(name, *args, **kwargs)

        with patch.object(_LazyLanceDB, "_module", None):
            with patch.object(builtins, "__import__", side_effect=fake_import) as mock_import:
                assert _LazyLanceDB.resolve() is fake_module
                assert _LazyLanceDB.resolve() is fake_module

        lancedb_imports = [call for call in mock_import.call_args_list if call.args[0] == "lancedb"]
        assert len(lancedb_imports) == 1


class TestConstructorDefaults:
    """Default constructor values."""

    def test_default_uri(self) -> None:
        backend = LanceDBVectorBackend()
        assert backend._uri == ".stackemic/lancedb"
        assert backend._db is None
        assert backend._table_prefix == ""

    def test_custom_uri(self) -> None:
        backend = LanceDBVectorBackend(uri="lancedb://remote")
        assert backend._uri == "lancedb://remote"

    def test_custom_table_prefix(self) -> None:
        backend = LanceDBVectorBackend(table_prefix="myapp_")
        assert backend._table_prefix == "myapp_"

    def test_connect_kwargs_preserved(self) -> None:
        backend = LanceDBVectorBackend(
            uri="mem://",
            read_consistency_interval=0,
        )
        assert backend._connect_kwargs == {"read_consistency_interval": 0}


class TestInjectedClient:
    """Pre-connected db is used directly, no lazy connect."""

    def test_db_stored_as_injected(self, fake_db) -> None:
        backend = LanceDBVectorBackend(db=fake_db)
        assert backend._db is fake_db

    def test_ensure_connected_returns_injected(self, fake_db) -> None:
        backend = LanceDBVectorBackend(db=fake_db)
        assert backend._ensure_connected() is fake_db

    def test_no_lazy_connect_when_db_injected(self, fake_db) -> None:
        backend = LanceDBVectorBackend(db=fake_db)
        with patch.object(_LazyLanceDB, "connect") as mock_connect:
            backend._ensure_connected()
            mock_connect.assert_not_called()

    def test_lazy_connect_when_no_db(self) -> None:
        backend = LanceDBVectorBackend(uri="mem://")
        with patch.object(_LazyLanceDB, "connect") as mock_connect:
            mock_connect.return_value = MagicMock()
            backend._ensure_connected()
            mock_connect.assert_called_once_with("mem://")


class TestScanRows:
    async def test_applies_structured_filters_and_field_projection(self) -> None:
        rows = [{"chunk_id": "chunk-1", "revision": "rev-1"}]
        builder = FakeSearchBuilder(rows)
        table = MagicMock()
        table.version = 7
        table.search.return_value = builder
        backend = LanceDBVectorBackend()
        backend.table = MagicMock(return_value=table)  # type: ignore[method-assign]

        result = await backend.scan_rows(
            "chunks",
            filters={"workspace_id": "workspace-1"},
            fields=["chunk_id", "revision"],
            page_size=100,
            cursor=None,
            snapshot=None,
        )

        assert result.items == rows
        assert result.snapshot == "7"
        assert result.next_cursor is None
        assert builder.where_clause == "`workspace_id` = 'workspace-1'"
        assert builder.selected_fields == ["chunk_id", "revision"]


class TestHealth:
    """health() in disconnected, connected, and error states."""

    @pytest.mark.asyncio
    async def test_disconnected(self) -> None:
        backend = LanceDBVectorBackend()
        result = await backend.health()
        assert result == {
            "status": "disconnected",
            "uri": ".stackemic/lancedb",
            "connected": False,
            "table_names": [],
        }

    @pytest.mark.asyncio
    async def test_connected(self, fake_db) -> None:
        backend = LanceDBVectorBackend(db=fake_db)
        result = await backend.health()
        assert result["status"] == "connected"
        assert result["connected"] is True
        assert result["table_names"] == ["test_table"]

    @pytest.mark.asyncio
    async def test_error(self) -> None:
        err_db = MagicMock()
        err_db.list_tables.side_effect = RuntimeError("db blew up")
        backend = LanceDBVectorBackend(db=err_db)
        result = await backend.health()
        assert result["status"] == "error"
        assert result["connected"] is False
        assert result["error"] == "db blew up"


class TestTableEscapeHatch:
    """table(name) delegates to db.open_table with resolved name."""

    def test_opens_table_by_resolved_name(self, fake_db) -> None:
        backend = LanceDBVectorBackend(db=fake_db)
        result = backend.table("my_idx")
        fake_db.open_table.assert_called_once_with("my_idx")
        assert result is fake_db.open_table.return_value

    def test_respects_table_prefix(self) -> None:
        db = MagicMock()
        backend = LanceDBVectorBackend(db=db, table_prefix="pfx_")
        backend.table("my_idx")
        db.open_table.assert_called_once_with("pfx_my_idx")

    def test_ensures_connection(self) -> None:
        backend = LanceDBVectorBackend(uri="mem://")
        with patch.object(_LazyLanceDB, "connect") as mock_connect:
            mock_db = MagicMock()
            mock_connect.return_value = mock_db
            backend.table("t")
            mock_connect.assert_called_once()
            mock_db.open_table.assert_called_once_with("t")


class TestTablePrefixing:
    """resolve_table_name behaviour."""

    def test_no_prefix_returns_name_unchanged(self) -> None:
        backend = LanceDBVectorBackend()
        assert backend.resolve_table_name("test") == "test"

    def test_prefix_prepended(self) -> None:
        backend = LanceDBVectorBackend(table_prefix="vec_")
        assert backend.resolve_table_name("test") == "vec_test"

    def test_empty_prefix(self) -> None:
        backend = LanceDBVectorBackend(table_prefix="")
        assert backend.resolve_table_name("test") == "test"


class TestTableEnumeration:
    """The current paginated LanceDB table API is consumed completely."""

    def test_list_table_names_follows_page_tokens(self) -> None:
        first_page = MagicMock(tables=["alpha"], page_token="next-page")
        final_page = MagicMock(tables=["beta"], page_token=None)
        db = MagicMock()
        db.list_tables.side_effect = [first_page, final_page]
        backend = LanceDBVectorBackend(db=db)

        assert backend._list_table_names() == ["alpha", "beta"]
        assert db.list_tables.call_args_list == [
            call(page_token=None),
            call(page_token="next-page"),
        ]


class TestVectorBackendProtocol:
    """LanceDBVectorBackend satisfies the VectorBackend protocol at runtime."""

    def test_isinstance_vector_backend(self) -> None:
        backend = LanceDBVectorBackend()
        assert isinstance(backend, VectorBackend)

    def test_protocol_methods_present(self) -> None:
        backend = LanceDBVectorBackend()
        for method in (
            "create_index",
            "delete_index",
            "ensure_fts_index",
            "ensure_filter_indexes",
            "optimize_index",
            "list_indexes",
            "get_index_info",
            "upsert_vectors",
            "delete_vectors",
            "query",
        ):
            assert hasattr(backend, method)


class TestFTSIndexLifecycle:
    @pytest.mark.asyncio
    async def test_creates_missing_fts_index(self) -> None:
        table = MagicMock()
        table.list_indices.return_value = []
        db = MagicMock()
        db.list_tables.return_value = SimpleNamespace(tables=["embedding_docs"], page_token=None)
        db.open_table.return_value = table
        backend = LanceDBVectorBackend(db=db)

        await backend.ensure_fts_index(
            "embedding_docs",
            "text",
            language="English",
            stem=True,
        )

        [call] = table.create_index.call_args_list
        assert call.args == ("text",)
        config = call.kwargs["config"]
        assert (type(config).__name__, config.language, config.stem) == ("FTS", "English", True)
        assert call.kwargs["name"] == "text_idx"
        assert call.kwargs["replace"] is False

    @pytest.mark.asyncio
    async def test_existing_fts_index_is_not_recreated(self) -> None:
        table = MagicMock()
        table.list_indices.return_value = [
            SimpleNamespace(name="text_idx", index_type="FTS", columns=["text"])
        ]
        db = MagicMock()
        db.list_tables.return_value = SimpleNamespace(tables=["embedding_docs"], page_token=None)
        db.open_table.return_value = table
        backend = LanceDBVectorBackend(db=db)

        await backend.ensure_fts_index("embedding_docs", "text")

        table.create_index.assert_not_called()

    @pytest.mark.asyncio
    async def test_conflicting_named_index_is_rejected(self) -> None:
        table = MagicMock()
        table.list_indices.return_value = [
            SimpleNamespace(name="text_idx", index_type="BTREE", columns=["text"])
        ]
        db = MagicMock()
        db.list_tables.return_value = SimpleNamespace(tables=["embedding_docs"], page_token=None)
        db.open_table.return_value = table
        backend = LanceDBVectorBackend(db=db)

        with pytest.raises(VectorError, match="is not the declared FTS index"):
            await backend.ensure_fts_index("embedding_docs", "text")

    @pytest.mark.asyncio
    async def test_missing_table_raises(self) -> None:
        backend = LanceDBVectorBackend(db=_db_without_tables())

        with pytest.raises(VectorIndexNotFoundError):
            await backend.ensure_fts_index("missing", "text")

    @pytest.mark.asyncio
    async def test_optimize_index_refreshes_search_indexes(self) -> None:
        table = MagicMock()
        db = MagicMock()
        db.list_tables.return_value = SimpleNamespace(tables=["embedding_docs"], page_token=None)
        db.open_table.return_value = table
        backend = LanceDBVectorBackend(db=db)

        await backend.optimize_index("embedding_docs")

        table.optimize.assert_called_once_with(cleanup_older_than=None)

    @pytest.mark.asyncio
    async def test_optimize_index_passes_the_retention_to_lancedb(self) -> None:
        table = MagicMock()
        db = MagicMock()
        db.list_tables.return_value = SimpleNamespace(tables=["embedding_docs"], page_token=None)
        db.open_table.return_value = table
        backend = LanceDBVectorBackend(db=db)

        await backend.optimize_index("embedding_docs", cleanup_older_than=timedelta(hours=1))

        table.optimize.assert_called_once_with(cleanup_older_than=timedelta(hours=1))

    @pytest.mark.asyncio
    @pytest.mark.parametrize("retention", [3600, "1h", True])
    async def test_optimize_index_rejects_a_retention_that_is_not_a_timedelta(
        self, retention
    ) -> None:
        table = MagicMock()
        db = MagicMock()
        db.open_table.return_value = table
        backend = LanceDBVectorBackend(db=db)

        with pytest.raises(TypeError, match="cleanup_older_than"):
            await backend.optimize_index("embedding_docs", cleanup_older_than=retention)

        table.optimize.assert_not_called()

    @pytest.mark.asyncio
    async def test_optimize_index_rejects_a_negative_retention(self) -> None:
        table = MagicMock()
        db = MagicMock()
        db.open_table.return_value = table
        backend = LanceDBVectorBackend(db=db)

        with pytest.raises(ValueError, match="cleanup_older_than"):
            await backend.optimize_index("embedding_docs", cleanup_older_than=timedelta(-1))

        table.optimize.assert_not_called()


def _table_db(table: MagicMock, name: str = "embedding_docs") -> MagicMock:
    db = MagicMock()
    db.list_tables.return_value = SimpleNamespace(tables=[name], page_token=None)
    db.open_table.return_value = table
    return db


class TestFilterIndexLifecycle:
    @pytest.mark.asyncio
    async def test_creates_each_missing_filter_index_under_the_field_name(self) -> None:
        from lancedb.index import Bitmap, BTree

        table = MagicMock()
        table.list_indices.return_value = []
        backend = LanceDBVectorBackend(db=_table_db(table))

        await backend.ensure_filter_indexes(
            "embedding_docs", {"tenant_id": "bitmap", "generation": "btree"}
        )

        calls = table.create_index.call_args_list
        assert [(c.args, c.kwargs["name"], c.kwargs["replace"]) for c in calls] == [
            (("generation",), "generation_idx", True),
            (("tenant_id",), "tenant_id_idx", True),
        ]
        assert isinstance(calls[0].kwargs["config"], BTree)
        assert isinstance(calls[1].kwargs["config"], Bitmap)

    @pytest.mark.asyncio
    async def test_an_index_of_the_declared_kind_is_kept(self) -> None:
        table = MagicMock()
        table.list_indices.return_value = [
            SimpleNamespace(name="tenant_id_idx", index_type="Bitmap", columns=["tenant_id"])
        ]
        backend = LanceDBVectorBackend(db=_table_db(table))

        await backend.ensure_filter_indexes("embedding_docs", {"tenant_id": "bitmap"})

        table.create_index.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_index_of_another_kind_is_replaced(self) -> None:
        table = MagicMock()
        table.list_indices.return_value = [
            SimpleNamespace(name="tenant_id_idx", index_type="BTree", columns=["tenant_id"])
        ]
        backend = LanceDBVectorBackend(db=_table_db(table))

        await backend.ensure_filter_indexes("embedding_docs", {"tenant_id": "bitmap"})

        table.create_index.assert_called_once()
        assert table.create_index.call_args.kwargs["replace"] is True

    @pytest.mark.asyncio
    async def test_a_full_text_index_with_the_same_name_is_rejected(self) -> None:
        table = MagicMock()
        table.list_indices.return_value = [
            SimpleNamespace(name="text_idx", index_type="FTS", columns=["text"])
        ]
        backend = LanceDBVectorBackend(db=_table_db(table))

        with pytest.raises(VectorError, match="is not a filter index"):
            await backend.ensure_filter_indexes("embedding_docs", {"text": "btree"})

        table.create_index.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_unknown_kind_is_rejected(self) -> None:
        table = MagicMock()
        table.list_indices.return_value = []
        backend = LanceDBVectorBackend(db=_table_db(table))

        with pytest.raises(ValueError, match="'btree' or 'bitmap'"):
            await backend.ensure_filter_indexes("embedding_docs", {"kind": "hash"})

    @pytest.mark.asyncio
    async def test_missing_table_raises(self) -> None:
        backend = LanceDBVectorBackend(db=_db_without_tables())

        with pytest.raises(VectorIndexNotFoundError):
            await backend.ensure_filter_indexes("missing", {"kind": "btree"})


class TestIndexMetadata:
    """Fake-client tests for index metadata CRUD."""

    @pytest.mark.asyncio
    async def test_create_index_defaults(self, fake_db: MagicMock) -> None:
        backend = LanceDBVectorBackend(db=fake_db)
        result = await backend.create_index("test_idx", dimension=128)
        assert isinstance(result, IndexInfo)
        assert result.name == "test_idx"
        assert result.dimension == 128
        assert result.metric == "cosine"
        assert result.vector_count == 0
        assert result.config == {}

    @pytest.mark.asyncio
    async def test_create_index_custom_metric(self, fake_db: MagicMock) -> None:
        backend = LanceDBVectorBackend(db=fake_db)
        result = await backend.create_index("test_idx", dimension=64, metric="l2")
        assert result.metric == "l2"

    @pytest.mark.asyncio
    async def test_create_index_with_config(self, fake_db: MagicMock) -> None:
        backend = LanceDBVectorBackend(db=fake_db)
        result = await backend.create_index("test_idx", dimension=64, num_partitions=10)
        assert result.config == {"num_partitions": 10}

    @pytest.mark.asyncio
    async def test_create_index_resolves_table_name(self) -> None:
        db = MagicMock()
        backend = LanceDBVectorBackend(db=db, table_prefix="pfx_")
        await backend.create_index("my_idx", dimension=128)
        db.create_table.assert_called_once()
        args, kwargs = db.create_table.call_args
        assert kwargs.get("name", args[0]) == "pfx_my_idx"

    @pytest.mark.asyncio
    async def test_create_index_schema_structure(self, fake_db: MagicMock) -> None:
        backend = LanceDBVectorBackend(db=fake_db)
        await backend.create_index("test_idx", dimension=256)
        schema = fake_db.create_table.call_args[1]["schema"]
        assert isinstance(schema, pa.Schema)
        assert schema.field("vector").type == pa.list_(pa.float32(), 256)

    @pytest.mark.asyncio
    async def test_create_index_accepts_declared_schema_fields_and_upsert_key(
        self, fake_db: MagicMock
    ) -> None:
        backend = LanceDBVectorBackend(db=fake_db)

        await backend.create_index(
            "test_idx",
            dimension=3,
            vector_column="embedding",
            upsert_key="artifact_id",
            schema_fields=[
                {"name": "artifact_type", "type": "str"},
                {"name": "exists_on_disk", "type": "bool"},
            ],
        )

        schema = fake_db.create_table.call_args[1]["schema"]
        assert schema.field("embedding").type == pa.list_(pa.float32(), 3)
        assert schema.field("artifact_id").type == pa.string()
        assert schema.field("artifact_type").type == pa.string()
        assert schema.field("exists_on_disk").type == pa.bool_()
        assert schema.metadata[b"upsert_key"] == b"artifact_id"

    @pytest.mark.asyncio
    async def test_delete_index(self, fake_db: MagicMock) -> None:
        backend = LanceDBVectorBackend(db=fake_db)
        await backend.delete_index("test_table")
        fake_db.drop_table.assert_called_once_with("test_table")

    @pytest.mark.asyncio
    async def test_delete_index_respects_prefix(self) -> None:
        db = MagicMock()
        db.list_tables.return_value = SimpleNamespace(tables=["pfx_my_idx"], page_token=None)
        backend = LanceDBVectorBackend(db=db, table_prefix="pfx_")
        await backend.delete_index("my_idx")
        db.drop_table.assert_called_once_with("pfx_my_idx")

    @pytest.mark.asyncio
    async def test_delete_index_missing_raises(self) -> None:
        db = MagicMock()
        db.list_tables.return_value = SimpleNamespace(tables=["existing"], page_token=None)
        backend = LanceDBVectorBackend(db=db)
        with pytest.raises(VectorIndexNotFoundError) as exc:
            await backend.delete_index("nonexistent")
        assert exc.value.index_name == "nonexistent"

    @pytest.mark.asyncio
    async def test_list_indexes_empty(self) -> None:
        db = MagicMock()
        db.list_tables.return_value = SimpleNamespace(tables=[], page_token=None)
        backend = LanceDBVectorBackend(db=db)
        result = await backend.list_indexes()
        assert result == []

    @pytest.mark.asyncio
    async def test_list_indexes_returns_infos(self) -> None:
        schema = _vector_schema(
            [
                pa.field("vector", pa.list_(pa.float32(), 128)),
                pa.field("id", pa.string()),
            ]
        )
        tbl = MagicMock()
        tbl.schema = schema
        tbl.count_rows.return_value = 5
        db = MagicMock()
        db.list_tables.return_value = SimpleNamespace(tables=["idx_a", "idx_b"], page_token=None)
        db.open_table.return_value = tbl
        backend = LanceDBVectorBackend(db=db)
        result = await backend.list_indexes()
        assert len(result) == 2
        assert result[0].name == "idx_a"
        assert result[0].dimension == 128
        assert result[0].vector_count == 5
        assert result[1].name == "idx_b"

    @pytest.mark.asyncio
    async def test_list_indexes_filters_by_prefix(self) -> None:
        schema = _vector_schema(
            [
                pa.field("vector", pa.list_(pa.float32(), 64)),
                pa.field("id", pa.string()),
            ]
        )
        tbl = MagicMock()
        tbl.schema = schema
        tbl.count_rows.return_value = 0
        db = MagicMock()
        db.list_tables.return_value = SimpleNamespace(
            tables=["vec_a", "vec_b", "other_c"], page_token=None
        )
        db.open_table.return_value = tbl
        backend = LanceDBVectorBackend(db=db, table_prefix="vec_")
        result = await backend.list_indexes()
        assert len(result) == 2
        assert result[0].name == "a"
        assert result[1].name == "b"

    @pytest.mark.asyncio
    async def test_get_index_info(self) -> None:
        schema = _vector_schema(
            [
                pa.field("vector", pa.list_(pa.float32(), 256)),
                pa.field("id", pa.string()),
            ]
        )
        tbl = MagicMock()
        tbl.schema = schema
        tbl.count_rows.return_value = 42
        db = MagicMock()
        db.list_tables.return_value = SimpleNamespace(tables=["my_idx"], page_token=None)
        db.open_table.return_value = tbl
        backend = LanceDBVectorBackend(db=db)
        result = await backend.get_index_info("my_idx")
        assert isinstance(result, IndexInfo)
        assert result.name == "my_idx"
        assert result.dimension == 256
        assert result.vector_count == 42

    @pytest.mark.asyncio
    async def test_get_index_info_missing_raises(self) -> None:
        backend = LanceDBVectorBackend(db=_db_without_tables("other"))
        with pytest.raises(VectorIndexNotFoundError) as exc:
            await backend.get_index_info("nonexistent")
        assert exc.value.index_name == "nonexistent"

    @pytest.mark.asyncio
    async def test_get_index_info_with_prefix(self) -> None:
        schema = _vector_schema(
            [
                pa.field("vector", pa.list_(pa.float32(), 128)),
                pa.field("id", pa.string()),
            ]
        )
        tbl = MagicMock()
        tbl.schema = schema
        tbl.count_rows.return_value = 10
        db = MagicMock()
        db.list_tables.return_value = SimpleNamespace(tables=["pfx_my_idx"], page_token=None)
        db.open_table.return_value = tbl
        backend = LanceDBVectorBackend(db=db, table_prefix="pfx_")
        result = await backend.get_index_info("my_idx")
        assert result.name == "my_idx"
        assert result.dimension == 128

    @pytest.mark.asyncio
    async def test_get_index_info_parses_metadata(self) -> None:
        schema = _vector_schema(
            [
                pa.field("vector", pa.list_(pa.float32(), 64)),
                pa.field("id", pa.string()),
            ]
        ).with_metadata({"metric": "l2", "num_partitions": "10"})
        tbl = MagicMock()
        tbl.schema = schema
        tbl.count_rows.return_value = 0
        db = MagicMock()
        db.list_tables.return_value = SimpleNamespace(tables=["my_idx"], page_token=None)
        db.open_table.return_value = tbl
        backend = LanceDBVectorBackend(db=db)
        result = await backend.get_index_info("my_idx")
        assert result.metric == "l2"
        assert result.config == {
            "num_partitions": "10",
            "actual_vector_field": "vector",
            "actual_field_names": ["id", "vector"],
            "actual_field_types": {"id": "str", "vector": "vector<float32,64>"},
        }


class TestUpsertVectors:
    """Fake-table tests for upsert_vectors."""

    @pytest.mark.asyncio
    async def test_missing_index_raises(self) -> None:
        backend = LanceDBVectorBackend(db=_db_without_tables("other"))
        with pytest.raises(VectorIndexNotFoundError) as exc:
            await backend.upsert_vectors("nonexistent", [[1.0]])
        assert exc.value.index_name == "nonexistent"

    @pytest.mark.asyncio
    async def test_dimension_mismatch_raises(self) -> None:
        schema = _vector_schema(
            [
                pa.field("vector", pa.list_(pa.float32(), 3)),
                pa.field("id", pa.string()),
            ]
        )
        tbl = MagicMock()
        tbl.schema = schema
        db = MagicMock()
        db.list_tables.return_value = SimpleNamespace(tables=["test_idx"], page_token=None)
        db.open_table.return_value = tbl
        backend = LanceDBVectorBackend(db=db)
        with pytest.raises(VectorDimensionMismatchError) as exc:
            await backend.upsert_vectors("test_idx", [[1.0, 2.0]])
        assert exc.value.expected == 3
        assert exc.value.got == 2

    @pytest.mark.asyncio
    async def test_no_metadata_auto_ids(self) -> None:
        schema = _vector_schema(
            [
                pa.field("vector", pa.list_(pa.float32(), 2)),
                pa.field("id", pa.string()),
            ]
        )
        tbl = MagicMock()
        tbl.schema = schema
        db = MagicMock()
        db.list_tables.return_value = SimpleNamespace(tables=["test_idx"], page_token=None)
        db.open_table.return_value = tbl
        backend = LanceDBVectorBackend(db=db)
        result = await backend.upsert_vectors("test_idx", [[1.0, 2.0], [3.0, 4.0]])
        assert result == 2
        chain = tbl.merge_insert.return_value.when_matched_update_all.return_value.when_not_matched_insert_all.return_value
        call_data = _executed_merge_rows(chain)
        assert len(call_data) == 2
        assert call_data[0]["id"] == "0"
        assert call_data[1]["id"] == "1"
        assert call_data[0]["vector"] == [1.0, 2.0]
        assert call_data[1]["vector"] == [3.0, 4.0]

    @pytest.mark.asyncio
    async def test_metadata_pairing(self) -> None:
        schema = _vector_schema(
            [
                pa.field("vector", pa.list_(pa.float32(), 2)),
                pa.field("id", pa.string()),
            ]
        )
        tbl = MagicMock()
        tbl.schema = schema
        db = MagicMock()
        db.list_tables.return_value = SimpleNamespace(tables=["test_idx"], page_token=None)
        db.open_table.return_value = tbl
        backend = LanceDBVectorBackend(db=db)
        result = await backend.upsert_vectors(
            "test_idx", [[1.0, 2.0]], metadata=[{"label": "foo", "score": 0.9}]
        )
        assert result == 1
        chain = tbl.merge_insert.return_value.when_matched_update_all.return_value.when_not_matched_insert_all.return_value
        call_data = _executed_merge_rows(chain)
        assert call_data[0]["id"] == "0"
        assert call_data[0]["vector"] == [1.0, 2.0]
        assert call_data[0]["label"] == "foo"
        assert call_data[0]["score"] == 0.9

    @pytest.mark.asyncio
    async def test_dict_entries_preserve_fields(self) -> None:
        schema = _vector_schema(
            [
                pa.field("vector", pa.list_(pa.float32(), 3)),
                pa.field("id", pa.string()),
            ]
        )
        tbl = MagicMock()
        tbl.schema = schema
        db = MagicMock()
        db.list_tables.return_value = SimpleNamespace(tables=["test_idx"], page_token=None)
        db.open_table.return_value = tbl
        backend = LanceDBVectorBackend(db=db)
        result = await backend.upsert_vectors(
            "test_idx",
            [
                {"vector": [1.0, 2.0, 3.0], "id": "my_id", "source": "test"},
            ],
        )
        assert result == 1
        chain = tbl.merge_insert.return_value.when_matched_update_all.return_value.when_not_matched_insert_all.return_value
        call_data = _executed_merge_rows(chain)
        assert call_data[0]["id"] == "my_id"
        assert call_data[0]["vector"] == [1.0, 2.0, 3.0]
        assert call_data[0]["source"] == "test"

    @pytest.mark.asyncio
    async def test_metadata_does_not_overwrite_existing_id(self) -> None:
        schema = _vector_schema(
            [
                pa.field("vector", pa.list_(pa.float32(), 2)),
                pa.field("id", pa.string()),
            ]
        )
        tbl = MagicMock()
        tbl.schema = schema
        db = MagicMock()
        db.list_tables.return_value = SimpleNamespace(tables=["test_idx"], page_token=None)
        db.open_table.return_value = tbl
        backend = LanceDBVectorBackend(db=db)
        result = await backend.upsert_vectors(
            "test_idx",
            [{"vector": [1.0, 2.0], "id": "keep"}],
            metadata=[{"id": "overwrite"}],
        )
        assert result == 1
        chain = tbl.merge_insert.return_value.when_matched_update_all.return_value.when_not_matched_insert_all.return_value
        call_data = _executed_merge_rows(chain)
        assert call_data[0]["id"] == "keep"

    @pytest.mark.asyncio
    async def test_merge_insert_error_never_deletes_existing_rows(self) -> None:
        schema = _vector_schema(
            [
                pa.field("vector", pa.list_(pa.float32(), 2)),
                pa.field("id", pa.string()),
            ]
        )
        tbl = MagicMock()
        tbl.schema = schema
        tbl.merge_insert.side_effect = AttributeError("no merge_insert")
        db = MagicMock()
        db.list_tables.return_value = SimpleNamespace(tables=["test_idx"], page_token=None)
        db.open_table.return_value = tbl
        backend = LanceDBVectorBackend(db=db)
        with pytest.raises(AttributeError, match="no merge_insert"):
            await backend.upsert_vectors("test_idx", [[1.0, 2.0], [3.0, 4.0]])

        tbl.delete.assert_not_called()
        tbl.add.assert_not_called()

    @pytest.mark.asyncio
    async def test_iterator_upsert_streams_bounded_batches_in_one_merge(self) -> None:
        schema = _vector_schema(
            [
                pa.field("vector", pa.list_(pa.float32(), 2)),
                pa.field("id", pa.string()),
            ]
        )
        tbl = MagicMock()
        tbl.schema = schema
        db = MagicMock()
        db.list_tables.return_value = SimpleNamespace(tables=["test_idx"], page_token=None)
        db.open_table.return_value = tbl
        backend = LanceDBVectorBackend(db=db, upsert_chunk_size=2)
        chain = tbl.merge_insert.return_value.when_matched_update_all.return_value.when_not_matched_insert_all.return_value
        batch_sizes: list[int] = []
        rows: list[dict[str, Any]] = []

        def consume(batches: Any) -> None:
            for batch in batches:
                batch_sizes.append(batch.num_rows)
                rows.extend(batch.to_pylist())

        chain.execute.side_effect = consume

        result = await backend.upsert_vectors(
            "test_idx",
            ([float(index), float(index + 1)] for index in range(5)),
        )

        assert result == 5
        assert batch_sizes == [2, 2, 1]
        assert [row["id"] for row in rows] == ["0", "1", "2", "3", "4"]
        chain.execute.assert_called_once()
        tbl.delete.assert_not_called()
        tbl.add.assert_not_called()

    @pytest.mark.asyncio
    async def test_stream_failure_does_not_enter_delete_add_fallback(self) -> None:
        schema = _vector_schema(
            [
                pa.field("vector", pa.list_(pa.float32(), 2)),
                pa.field("id", pa.string()),
            ]
        )
        tbl = MagicMock()
        tbl.schema = schema
        db = MagicMock()
        db.list_tables.return_value = SimpleNamespace(tables=["test_idx"], page_token=None)
        db.open_table.return_value = tbl
        backend = LanceDBVectorBackend(db=db, upsert_chunk_size=1)
        chain = tbl.merge_insert.return_value.when_matched_update_all.return_value.when_not_matched_insert_all.return_value

        def fail_after_first_batch(batches: Any) -> None:
            iterator = iter(batches)
            next(iterator)
            raise RuntimeError("write interrupted")

        chain.execute.side_effect = fail_after_first_batch

        with pytest.raises(RuntimeError, match="write interrupted"):
            await backend.upsert_vectors(
                "test_idx",
                ([float(index), float(index + 1)] for index in range(3)),
            )

        tbl.delete.assert_not_called()
        tbl.add.assert_not_called()

    @pytest.mark.asyncio
    async def test_custom_upsert_key_controls_merge_insert(self) -> None:
        schema = _vector_schema(
            [
                pa.field("embedding", pa.list_(pa.float32(), 3)),
                pa.field("id", pa.string()),
                pa.field("artifact_id", pa.string()),
            ],
            upsert_key="artifact_id",
        )
        tbl = MagicMock()
        tbl.schema = schema
        db = MagicMock()
        db.list_tables.return_value = SimpleNamespace(tables=["artifact_vectors"], page_token=None)
        db.open_table.return_value = tbl
        backend = LanceDBVectorBackend(db=db)

        await backend.upsert_vectors(
            "artifact_vectors",
            [{"embedding": [1.0, 2.0, 3.0], "artifact_id": "a1"}],
        )

        tbl.merge_insert.assert_called_once_with(on="artifact_id")
        chain = tbl.merge_insert.return_value.when_matched_update_all.return_value.when_not_matched_insert_all.return_value
        row = _executed_merge_rows(chain)[0]
        assert row["artifact_id"] == "a1"
        assert row["id"] == "a1"

    @pytest.mark.asyncio
    async def test_custom_upsert_key_missing_raises(self) -> None:
        schema = _vector_schema(
            [
                pa.field("embedding", pa.list_(pa.float32(), 3)),
                pa.field("id", pa.string()),
                pa.field("artifact_id", pa.string()),
            ],
            upsert_key="artifact_id",
        )
        tbl = MagicMock()
        tbl.schema = schema
        db = MagicMock()
        db.list_tables.return_value = SimpleNamespace(tables=["artifact_vectors"], page_token=None)
        db.open_table.return_value = tbl
        backend = LanceDBVectorBackend(db=db)

        with pytest.raises(Exception, match="upsert key 'artifact_id'"):
            await backend.upsert_vectors(
                "artifact_vectors",
                [{"embedding": [1.0, 2.0, 3.0]}],
            )


class TestDeleteVectors:
    """Fake-table tests for delete_vectors."""

    @pytest.mark.asyncio
    async def test_missing_index_raises(self) -> None:
        backend = LanceDBVectorBackend(db=_db_without_tables("other"))
        with pytest.raises(VectorIndexNotFoundError) as exc:
            await backend.delete_vectors("nonexistent", ["a"])
        assert exc.value.index_name == "nonexistent"

    @pytest.mark.asyncio
    async def test_filter_construction(self, fake_db) -> None:
        tbl = fake_db.open_table.return_value
        backend = LanceDBVectorBackend(db=fake_db)
        result = await backend.delete_vectors("test_table", ["abc", "def"])
        assert result == 2
        tbl.delete.assert_called_once_with("`id` IN ('abc', 'def')")

    @pytest.mark.asyncio
    async def test_delete_uses_schema_upsert_key(self) -> None:
        schema = pa.schema(
            [
                pa.field("embedding", pa.list_(pa.float32(), 3)),
                pa.field("id", pa.string()),
                pa.field("artifact_id", pa.string()),
            ]
        ).with_metadata({"upsert_key": "artifact_id"})
        tbl = MagicMock()
        tbl.schema = schema
        db = MagicMock()
        db.list_tables.return_value = SimpleNamespace(tables=["artifact_vectors"], page_token=None)
        db.open_table.return_value = tbl
        backend = LanceDBVectorBackend(db=db)

        result = await backend.delete_vectors("artifact_vectors", ["a1", "a2"])

        assert result == 2
        tbl.delete.assert_called_once_with("`artifact_id` IN ('a1', 'a2')")

    @pytest.mark.asyncio
    async def test_special_chars_in_ids(self, fake_db) -> None:
        tbl = fake_db.open_table.return_value
        backend = LanceDBVectorBackend(db=fake_db)
        result = await backend.delete_vectors("test_table", ["it's", 'say"'])
        assert result == 2
        assert tbl.delete.call_args[0][0] == "`id` IN ('it''s', 'say\"')"

    @pytest.mark.asyncio
    async def test_return_count(self, fake_db) -> None:
        backend = LanceDBVectorBackend(db=fake_db)
        result = await backend.delete_vectors("test_table", ["a", "b", "c"])
        assert result == 3

    @pytest.mark.asyncio
    async def test_filters_are_applied_together_with_the_ids(self, fake_db) -> None:
        tbl = fake_db.open_table.return_value
        backend = LanceDBVectorBackend(db=fake_db)

        await backend.delete_vectors("test_table", ["abc", "def"], filters={"tenant_id": "t-a"})

        tbl.delete.assert_called_once_with("`id` IN ('abc', 'def') AND `tenant_id` = 't-a'")

    @pytest.mark.asyncio
    async def test_returns_the_row_count_that_lancedb_reports(self, fake_db) -> None:
        tbl = fake_db.open_table.return_value
        tbl.delete.return_value = SimpleNamespace(num_deleted_rows=1, version=7)
        backend = LanceDBVectorBackend(db=fake_db)

        assert await backend.delete_vectors("test_table", ["a", "b", "c"]) == 1

    @pytest.mark.asyncio
    async def test_a_large_delete_runs_one_commit_per_chunk(self, fake_db) -> None:
        tbl = fake_db.open_table.return_value
        tbl.delete.side_effect = [
            SimpleNamespace(num_deleted_rows=2, version=2),
            SimpleNamespace(num_deleted_rows=1, version=3),
            SimpleNamespace(num_deleted_rows=1, version=4),
        ]
        backend = LanceDBVectorBackend(db=fake_db, delete_chunk_size=2)

        deleted = await backend.delete_vectors(
            "test_table", ["a", "b", "c", "d", "e"], filters={"tenant_id": "t"}
        )

        assert deleted == 4  # the sum of the counts that LanceDB reports
        assert [call.args[0] for call in tbl.delete.call_args_list] == [
            "`id` IN ('a', 'b') AND `tenant_id` = 't'",
            "`id` IN ('c', 'd') AND `tenant_id` = 't'",
            "`id` IN ('e') AND `tenant_id` = 't'",
        ]

    @pytest.mark.asyncio
    async def test_empty_ids_delete_nothing_and_open_nothing(self, fake_db) -> None:
        backend = LanceDBVectorBackend(db=fake_db)

        assert await backend.delete_vectors("test_table", []) == 0

        fake_db.open_table.assert_not_called()

    @pytest.mark.parametrize("value", [0, -1])
    def test_delete_chunk_size_must_be_positive(self, value) -> None:
        with pytest.raises(ValueError, match="delete_chunk_size"):
            LanceDBVectorBackend(db=MagicMock(), delete_chunk_size=value)

    @pytest.mark.parametrize("value", [True, 1.5, "10"])
    def test_delete_chunk_size_must_be_an_integer(self, value) -> None:
        with pytest.raises(TypeError, match="delete_chunk_size"):
            LanceDBVectorBackend(db=MagicMock(), delete_chunk_size=value)


class TestQuery:
    @pytest.mark.asyncio
    async def test_missing_index_raises(self) -> None:
        backend = LanceDBVectorBackend(db=_db_without_tables("other"))
        with pytest.raises(VectorIndexNotFoundError) as exc:
            await backend.query(VectorQuery.from_model(EmbeddingDoc).semantic([1.0, 2.0]))
        assert exc.value.index_name == "embedding_docs"

    @pytest.mark.asyncio
    async def test_builds_query_with_filters_and_limit(self) -> None:
        builder = FakeSearchBuilder(
            [
                {"id": "doc-1", "_distance": 0.2, "kind": "doc"},
            ]
        )
        table = MagicMock()
        table.schema = _vector_schema(
            [pa.field("embedding", pa.list_(pa.float32(), 2)), pa.field("id", pa.string())]
        )
        table.search.return_value = builder
        db = MagicMock()
        db.list_tables.return_value = SimpleNamespace(tables=["embedding_docs"], page_token=None)
        db.open_table.return_value = table
        backend = LanceDBVectorBackend(db=db)
        query = (
            VectorQuery.from_model(EmbeddingDoc)
            .semantic([1.0, 2.0])
            .where({"kind": "doc"})
            .limit(3)
        )
        result = await backend.query(query)
        table.search.assert_called_once_with(
            [1.0, 2.0], query_type="vector", vector_column_name="embedding"
        )
        assert builder.where_clause == "`kind` = 'doc'"
        assert builder.limit_count == 3
        assert result.total == 1

    @pytest.mark.asyncio
    async def test_maps_rows_without_vectors_by_default(self) -> None:
        builder = FakeSearchBuilder(
            [
                {"id": "doc-1", "_distance": 0.2, "title": "First", "embedding": [1.0, 2.0]},
            ]
        )
        table = MagicMock()
        table.schema = _vector_schema(
            [pa.field("embedding", pa.list_(pa.float32(), 2)), pa.field("id", pa.string())]
        )
        table.search.return_value = builder
        db = MagicMock()
        db.list_tables.return_value = SimpleNamespace(tables=["embedding_docs"], page_token=None)
        db.open_table.return_value = table
        backend = LanceDBVectorBackend(db=db)
        result = await backend.query(VectorQuery.from_model(EmbeddingDoc).semantic([1.0, 2.0]))
        assert result.total == 1
        assert result.results[0].id == "doc-1"
        assert result.results[0].score == 0.8
        assert result.results[0].raw_score == 0.2
        assert result.results[0].metadata == {"title": "First"}
        assert result.results[0].vector is None

    @pytest.mark.asyncio
    async def test_includes_vectors_when_requested(self) -> None:
        builder = FakeSearchBuilder(
            [
                {"id": "doc-1", "_distance": 0.1, "embedding": [1.0, 2.0]},
            ]
        )
        table = MagicMock()
        table.schema = _vector_schema(
            [pa.field("embedding", pa.list_(pa.float32(), 2)), pa.field("id", pa.string())]
        )
        table.search.return_value = builder
        db = MagicMock()
        db.list_tables.return_value = SimpleNamespace(tables=["embedding_docs"], page_token=None)
        db.open_table.return_value = table
        backend = LanceDBVectorBackend(db=db)
        result = await backend.query(
            VectorQuery.from_model(EmbeddingDoc).semantic([1.0, 2.0]),
            include_vectors=True,
        )
        assert result.results[0].score == 0.9
        assert result.results[0].metadata == {}
        assert result.results[0].vector == [1.0, 2.0]

    @pytest.mark.asyncio
    async def test_maps_hybrid_relevance_score(self) -> None:
        builder = FakeSearchBuilder(
            [
                {
                    "id": "doc-1",
                    "_relevance_score": 0.75,
                    "text": "stackemic guide",
                },
            ]
        )
        table = MagicMock()
        table.schema = _vector_schema(
            [pa.field("embedding", pa.list_(pa.float32(), 2)), pa.field("id", pa.string())]
        )
        table.search.return_value = builder
        db = MagicMock()
        db.list_tables.return_value = SimpleNamespace(tables=["embedding_docs"], page_token=None)
        db.open_table.return_value = table
        backend = LanceDBVectorBackend(db=db)

        result = await backend.query(
            VectorQuery.from_model(EmbeddingDoc).hybrid(
                vector=[1.0, 2.0],
                fts_query="stackemic",
            )
        )

        assert result.results[0].score == pytest.approx(0.75 / 1.75)
        assert result.results[0].metadata == {"text": "stackemic guide"}

    @pytest.mark.asyncio
    async def test_lancedb_calls_are_offloaded_to_threads(self, monkeypatch) -> None:
        builder = FakeSearchBuilder(
            [
                {"id": "doc-1", "_distance": 0.1, "embedding": [1.0, 2.0]},
            ]
        )
        table = MagicMock()
        table.schema = _vector_schema(
            [pa.field("embedding", pa.list_(pa.float32(), 2)), pa.field("id", pa.string())]
        )
        table.search.return_value = builder
        db = MagicMock()
        db.list_tables.return_value = SimpleNamespace(tables=["embedding_docs"], page_token=None)
        db.open_table.return_value = table
        backend = LanceDBVectorBackend(db=db)
        calls = []

        async def fake_to_thread(func, *args, **kwargs):
            calls.append(func)
            return func(*args, **kwargs)

        monkeypatch.setattr(asyncio, "to_thread", fake_to_thread)

        await backend.query(VectorQuery.from_model(EmbeddingDoc).semantic([1.0, 2.0]))

        assert calls


class TestRealLanceDBBackend:
    @pytest.mark.asyncio
    async def test_tenant_identity_isolates_same_id_upsert_query_and_delete(
        self,
        tmp_path,
    ) -> None:
        backend = LanceDBVectorBackend(uri=str(tmp_path / "lancedb"))
        sync = VectorSync(backend)

        with tenant_scope("tenant-a"):
            tenant_a = TenantEmbeddingDoc(
                id="shared",
                tenant_id="tenant-a",
                text="A",
                embedding=[1.0, 0.0],
            )
            await sync.add(tenant_a)
        with tenant_scope("tenant-b"):
            tenant_b = TenantEmbeddingDoc(
                id="shared",
                tenant_id="tenant-b",
                text="B",
                embedding=[0.0, 1.0],
            )
            await sync.add(tenant_b)

        assert backend.table("tenant_embedding_docs").count_rows() == 2
        with tenant_scope("tenant-a"):
            rows = (
                await VectorQuery.from_model(TenantEmbeddingDoc).semantic([1.0, 0.0]).rows(backend)
            )
            assert [(row["id"], row["tenant_id"]) for row in rows] == [("shared", "tenant-a")]
            await sync.delete(tenant_a)
        with tenant_scope("tenant-b"):
            rows = (
                await VectorQuery.from_model(TenantEmbeddingDoc).semantic([0.0, 1.0]).rows(backend)
            )
            assert [(row["id"], row["tenant_id"]) for row in rows] == [("shared", "tenant-b")]

    @pytest.mark.asyncio
    async def test_vector_sync_add_is_immediately_fuzzy_searchable(self, tmp_path) -> None:
        backend = LanceDBVectorBackend(uri=str(tmp_path / "lancedb"))
        sync = VectorSync(backend)

        await sync.add(
            SearchableDoc(
                id="doc-1",
                text="stackemic vector guide",
                embedding=[1.0, 2.0],
            )
        )
        results = await backend.query(
            VectorQuery.from_model(SearchableDoc).fuzzy("stackemi").limit(1)
        )

        assert results.total == 1
        assert results.results[0].id == "doc-1"

    @pytest.mark.asyncio
    async def test_a_filtered_search_reads_only_the_rows_its_filter_indexes_select(
        self, tmp_path
    ) -> None:
        backend = LanceDBVectorBackend(uri=str(tmp_path / "lancedb"))
        await backend.create_index(
            "embedding_docs",
            2,
            vector_column="embedding",
            schema_fields=[
                {"name": "tenant_id", "type": "str"},
                {"name": "generation", "type": "int"},
            ],
        )
        await backend.ensure_filter_indexes(
            "embedding_docs", {"tenant_id": "bitmap", "generation": "btree"}
        )
        await backend.upsert_vectors(
            "embedding_docs",
            [
                {
                    "id": f"{tenant}-{n}",
                    "embedding": [1.0, float(n)],
                    "tenant_id": tenant,
                    "generation": 1,
                }
                for tenant in ("a", "b")
                for n in range(3)
            ],
        )
        await backend.optimize_index("embedding_docs")

        table = backend.table("embedding_docs")
        search = table.search([1.0, 0.0], vector_column_name="embedding").where(
            "tenant_id = 'b' AND generation = 1"
        )
        assert "ScalarIndexQuery" in search.limit(10).explain_plan(True)
        assert sorted(row["id"] for row in search.limit(10).to_list()) == ["b-0", "b-1", "b-2"]
        for name in ("tenant_id_idx", "generation_idx"):
            assert table.index_stats(name).num_unindexed_rows == 0

    @pytest.mark.asyncio
    async def test_rows_added_after_the_filter_index_are_found_before_optimize(
        self, tmp_path
    ) -> None:
        backend = LanceDBVectorBackend(uri=str(tmp_path / "lancedb"))
        await backend.create_index(
            "embedding_docs",
            2,
            vector_column="embedding",
            schema_fields=[{"name": "tenant_id", "type": "str"}],
        )
        await backend.ensure_filter_indexes("embedding_docs", {"tenant_id": "bitmap"})
        await backend.upsert_vectors(
            "embedding_docs", [{"id": "late", "embedding": [1.0, 0.0], "tenant_id": "a"}]
        )

        rows = (
            backend.table("embedding_docs")
            .search([1.0, 0.0], vector_column_name="embedding")
            .where("tenant_id = 'a'")
            .limit(5)
            .to_list()
        )
        assert [row["id"] for row in rows] == ["late"]

    @pytest.mark.asyncio
    async def test_metadata_columns_are_added_before_real_upsert(self, tmp_path) -> None:
        backend = LanceDBVectorBackend(uri=str(tmp_path / "lancedb"))

        await backend.create_index("embedding_docs", 2, vector_column="embedding")
        await backend.upsert_vectors(
            "embedding_docs",
            [{"id": "doc-1", "embedding": [1.0, 2.0]}],
            metadata=[{"kind": "guide", "score": 0.75}],
        )

        rows = backend.table("embedding_docs").search([1.0, 2.0]).limit(1).to_list()
        assert rows[0]["id"] == "doc-1"
        assert rows[0]["kind"] == "guide"
        assert rows[0]["score"] == 0.75

    @pytest.mark.asyncio
    async def test_delete_vectors_removes_real_rows_with_quoted_ids(self, tmp_path) -> None:
        backend = LanceDBVectorBackend(uri=str(tmp_path / "lancedb"))

        await backend.create_index("embedding_docs", 2, vector_column="embedding")
        await backend.upsert_vectors(
            "embedding_docs",
            [{"id": "it's", "embedding": [1.0, 2.0]}],
        )
        deleted = await backend.delete_vectors("embedding_docs", ["it's"])

        assert deleted == 1
        assert backend.table("embedding_docs").count_rows() == 0

    @pytest.mark.asyncio
    async def test_tenant_bulk_delete_is_one_version_and_leaves_other_tenants_alone(
        self, tmp_path
    ) -> None:
        backend = LanceDBVectorBackend(uri=str(tmp_path / "lancedb"))
        sync = VectorSync(backend)
        for tenant in ("tenant-a", "tenant-b"):
            with tenant_scope(tenant):
                await sync.add_all(
                    [
                        TenantEmbeddingDoc(
                            id=f"doc-{index}",
                            tenant_id=tenant,
                            text=tenant,
                            embedding=[1.0, float(index + 1)],
                        )
                        for index in range(30)
                    ]
                )
        table = backend.table("tenant_embedding_docs")
        version_before = table.version
        assert table.count_rows() == 60

        with tenant_scope("tenant-a"):
            deleted = await sync.delete(
                TenantEmbeddingDoc, ids=[f"doc-{index}" for index in range(20)]
            )

        table = backend.table("tenant_embedding_docs")
        assert deleted == 20
        assert table.version == version_before + 1
        remaining = table.search().select(["tenant_id"]).limit(100).to_list()
        counts = {
            tenant: sum(1 for row in remaining if row["tenant_id"] == tenant)
            for tenant in ("tenant-a", "tenant-b")
        }
        assert counts == {"tenant-a": 10, "tenant-b": 30}

    @pytest.mark.asyncio
    async def test_a_scope_filter_stops_a_delete_of_another_tenants_row(self, tmp_path) -> None:
        backend = LanceDBVectorBackend(uri=str(tmp_path / "lancedb"))
        sync = VectorSync(backend)
        with tenant_scope("tenant-a"):
            await sync.add(
                TenantEmbeddingDoc(id="doc", tenant_id="tenant-a", text="A", embedding=[1.0, 0.0])
            )
            stored_id = qualify_tenant_identity("tenant-a", "doc")

        deleted = await backend.delete_vectors(
            "tenant_embedding_docs", [stored_id], filters={"tenant_id": "tenant-b"}
        )

        assert deleted == 0
        assert backend.table("tenant_embedding_docs").count_rows() == 1

    @pytest.mark.asyncio
    async def test_optimize_with_a_retention_prunes_old_versions_and_ends_a_scan_snapshot(
        self, tmp_path
    ) -> None:
        backend = LanceDBVectorBackend(uri=str(tmp_path / "lancedb"))
        await backend.create_index("embedding_docs", 2, vector_column="embedding")
        await backend.upsert_vectors(
            "embedding_docs",
            [{"id": f"d{index}", "embedding": [1.0, float(index + 1)]} for index in range(6)],
        )
        first_page = await backend.scan_rows(
            "embedding_docs",
            filters={},
            fields=["id"],
            page_size=2,
            cursor=None,
            snapshot=None,
        )
        for index in range(4):
            await backend.delete_vectors("embedding_docs", [f"d{index}"])
        versions_before = len(backend.table("embedding_docs").list_versions())

        await backend.optimize_index("embedding_docs")  # LanceDB keeps versions for 7 days
        kept = len(backend.table("embedding_docs").list_versions())
        with pytest.warns(UserWarning, match="removes every version except the latest"):
            await backend.optimize_index("embedding_docs", cleanup_older_than=timedelta(0))
        pruned = backend.table("embedding_docs").list_versions()

        assert versions_before >= 6
        assert kept >= versions_before
        assert len(pruned) == 1
        assert backend.table("embedding_docs").count_rows() == 2
        assert first_page.next_cursor is not None
        with pytest.raises(VectorError, match="snapshot is unavailable"):
            await backend.scan_rows(
                "embedding_docs",
                filters={},
                fields=["id"],
                page_size=2,
                cursor=first_page.next_cursor,
                snapshot=first_page.snapshot,
            )

    @pytest.mark.asyncio
    async def test_a_scan_snapshot_never_pins_a_later_query_to_an_old_version(
        self, tmp_path
    ) -> None:
        backend = LanceDBVectorBackend(uri=str(tmp_path / "lancedb"))
        await backend.create_index("embedding_docs", 2, vector_column="embedding")
        await backend.upsert_vectors(
            "embedding_docs",
            [{"id": f"d{index}", "embedding": [1.0, float(index + 1)]} for index in range(4)],
        )
        first_page = await backend.scan_rows(
            "embedding_docs",
            filters={},
            fields=["id"],
            page_size=2,
            cursor=None,
            snapshot=None,
        )
        await backend.upsert_vectors("embedding_docs", [{"id": "late", "embedding": [9.0, 9.0]}])

        second_page = await backend.scan_rows(
            "embedding_docs",
            filters={},
            fields=["id"],
            page_size=2,
            cursor=first_page.next_cursor,
            snapshot=first_page.snapshot,
        )
        found = await backend.query(
            VectorQuery.from_model(EmbeddingDoc).semantic([9.0, 9.0]).limit(10)
        )

        assert second_page.snapshot == first_page.snapshot
        assert "late" not in [item["id"] for item in second_page.items]
        assert "late" in [result.id for result in found.results]

    @pytest.mark.filterwarnings("error::DeprecationWarning")
    @pytest.mark.asyncio
    async def test_fts_query_executes_against_real_lancedb(self, tmp_path) -> None:
        backend = LanceDBVectorBackend(uri=str(tmp_path / "lancedb"))

        await backend.create_index("embedding_docs", 2, vector_column="embedding")
        await backend.upsert_vectors(
            "embedding_docs",
            [{"id": "doc-1", "embedding": [1.0, 2.0]}],
            metadata=[{"text": "stackemic vector guide", "kind": "guide"}],
        )
        await backend.ensure_fts_index("embedding_docs", "text")

        results = await backend.query(
            VectorQuery.from_model(EmbeddingDoc).fts("vector", field="text").limit(1)
        )

        assert results.total == 1
        assert results.results[0].id == "doc-1"
        assert results.results[0].metadata["text"] == "stackemic vector guide"

    @pytest.mark.asyncio
    async def test_fuzzy_query_executes_against_real_lancedb(self, tmp_path) -> None:
        backend = LanceDBVectorBackend(uri=str(tmp_path / "lancedb"))

        await backend.create_index("embedding_docs", 2, vector_column="embedding")
        await backend.upsert_vectors(
            "embedding_docs",
            [{"id": "doc-1", "embedding": [1.0, 2.0]}],
            metadata=[{"text": "stackemic vector guide", "kind": "guide"}],
        )
        await backend.ensure_fts_index("embedding_docs", "text")
        await backend.ensure_fts_index("embedding_docs", "text")

        results = await backend.query(
            VectorQuery.from_model(EmbeddingDoc)
            .fuzzy("stackemi", field="text", fuzziness=1)
            .limit(1)
        )

        assert results.total == 1
        assert results.results[0].id == "doc-1"
        assert results.results[0].metadata["text"] == "stackemic vector guide"

    @pytest.mark.asyncio
    async def test_vector_query_all_hydrates_real_lancedb_result_id(self, tmp_path) -> None:
        backend = LanceDBVectorBackend(uri=str(tmp_path / "lancedb"))

        await backend.create_index("embedding_docs", 2, vector_column="embedding")
        await backend.upsert_vectors(
            "embedding_docs",
            [{"id": "doc-1", "embedding": [1.0, 2.0]}],
            metadata=[{"text": "stackemic vector guide", "kind": "guide"}],
        )

        results = await (
            VectorQuery.from_model(EmbeddingDoc).semantic([1.0, 2.0]).limit(1).all(backend)
        )

        assert results[0].id == "doc-1"
        assert results[0].text == "stackemic vector guide"
        assert results[0].kind == "guide"
