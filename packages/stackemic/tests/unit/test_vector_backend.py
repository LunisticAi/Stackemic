"""Tests for vector backend protocol, errors, and result types."""

from __future__ import annotations

from typing import Any, List

from stackemic.vectors.backend import (
    VectorBackend,
    VectorDimensionMismatchError,
    VectorError,
    VectorIndexNotFoundError,
    VectorSearchError,
)
from stackemic.vectors.query import VectorQuery
from stackemic.vectors.results import IndexInfo, SearchResult, SearchResults


class TestVectorErrors:
    def test_vector_error_base(self):
        err = VectorError("something went wrong")
        assert err.status == 500
        assert err.code == "vector_error"
        assert str(err) == "something went wrong"

    def test_vector_error_with_details(self):
        err = VectorError("failed", details={"provider": "lancedb"})
        assert err.details["provider"] == "lancedb"

    def test_index_not_found(self):
        err = VectorIndexNotFoundError("users")
        assert err.status == 404
        assert err.code == "vector_index_not_found"
        assert "users" in str(err)

    def test_dimension_mismatch(self):
        err = VectorDimensionMismatchError(expected=384, got=512)
        assert err.status == 422
        assert err.code == "vector_dimension_mismatch"
        assert "384" in str(err)
        assert "512" in str(err)

    def test_search_error(self):
        err = VectorSearchError("connection refused")
        assert err.status == 500
        assert err.code == "vector_search_error"
        assert "connection refused" in str(err)


class TestSearchResult:
    def test_basic_creation(self):
        result = SearchResult(id="vec1", score=0.95, metadata={"label": "test"})
        assert result.id == "vec1"
        assert result.score == 0.95
        assert result.metadata == {"label": "test"}
        assert result.vector is None

    def test_with_vector(self):
        result = SearchResult(id="vec1", score=0.95, vector=[0.1, 0.2, 0.3])
        assert result.vector == [0.1, 0.2, 0.3]

    def test_metadata_default(self):
        result = SearchResult(id="vec1", score=0.95)
        assert result.metadata == {}


class TestSearchResults:
    def test_empty_results(self):
        results = SearchResults()
        assert results.results == []
        assert results.total == 0

    def test_with_results(self):
        items = [SearchResult(id="a", score=0.9), SearchResult(id="b", score=0.8)]
        results = SearchResults(results=items, total=2)
        assert len(results.results) == 2
        assert results.total == 2

    def test_total_defaults_to_len(self):
        items = [SearchResult(id="a", score=0.9)]
        results = SearchResults(results=items)
        assert results.total == 1


class TestIndexInfo:
    def test_basic_creation(self):
        info = IndexInfo(name="test_index", dimension=384, metric="cosine")
        assert info.name == "test_index"
        assert info.dimension == 384
        assert info.metric == "cosine"
        assert info.vector_count == 0
        assert info.config == {}

    def test_with_vector_count(self):
        info = IndexInfo(name="docs", dimension=768, metric="l2", vector_count=1500)
        assert info.vector_count == 1500

    def test_with_config(self):
        info = IndexInfo(
            name="hybrid",
            dimension=384,
            metric="cosine",
            config={"max_connections": 16},
        )
        assert info.config["max_connections"] == 16


class TestVectorBackendProtocol:
    def test_is_protocol(self):
        assert isinstance(VectorBackend, type)

    def test_runtime_checkable(self):
        class FakeBackend:
            async def create_index(self, name, dimension, **config):
                return IndexInfo(name=name, dimension=dimension)

            async def delete_index(self, name):
                pass

            async def ensure_fts_index(self, index_name, field, **config):
                pass

            async def ensure_filter_indexes(self, index_name, indexes):
                pass

            async def optimize_index(self, index_name, *, cleanup_older_than=None):
                pass

            async def list_indexes(self) -> List[IndexInfo]:
                return []

            async def get_index_info(self, name):
                return IndexInfo(name=name, dimension=384)

            async def upsert_vectors(self, index_name, vectors, metadata=None) -> int:
                return len(vectors)

            async def delete_vectors(self, index_name, ids, *, filters=None) -> int:
                return len(ids)

            async def scan_rows(self, index_name, *, filters, fields):
                return []

            async def query(self, query: VectorQuery, **options: Any) -> SearchResults:
                return SearchResults()

            async def query_many(self, queries, **options):
                return [SearchResults() for _ in queries]

        assert isinstance(FakeBackend(), VectorBackend)

    def test_missing_method_not_checkable(self):
        class IncompleteBackend:
            async def create_index(self, name, dimension, **config):
                pass

        assert not isinstance(IncompleteBackend(), VectorBackend)
