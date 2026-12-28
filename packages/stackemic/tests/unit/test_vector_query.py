"""Focused unit tests for immutable VectorQuery behavior and backend delegation."""

from __future__ import annotations

from typing import Any, Literal

import pytest
from stackemic.core.identity.tenancy import tenant_scope
from stackemic.embeddings import EmbeddingIdentity, Embeddings
from stackemic.vectors import Vectors
from stackemic.vectors.backend import VectorError, VectorIndexNotFoundError
from stackemic.vectors.model import Embed, Tenant, Vector, VectorModel
from stackemic.vectors.query import VectorQuery
from stackemic.vectors.results import SearchResult, SearchResults

# ---------------------------------------------------------------------------
# Test helpers
# ---------------------------------------------------------------------------


class _RecordingEmbeddings:
    """Embedding runtime double: one provider named "semantic" that records its calls."""

    names = frozenset({"semantic"})

    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str], str]] = []

    def identity(self, name: str) -> EmbeddingIdentity:
        return EmbeddingIdentity(provider="test", model="semantic", revision="1", dimensions=4)

    async def embed(self, name: str, texts: Any, *, role: str) -> list[list[float]]:
        self.calls.append((name, list(texts), role))
        return [[0.4, 0.3, 0.2, 0.1] for _ in texts]


_EMBEDDINGS = _RecordingEmbeddings()


@pytest.fixture(autouse=True)
def _bound_embeddings():
    _EMBEDDINGS.calls.clear()
    with Embeddings.use(_EMBEDDINGS):
        yield


class _TestDoc(VectorModel):
    """Minimal VectorModel subclass for query binding."""

    __tablename__ = "test_docs"
    __source__ = "SourceDoc"
    __source_ids__ = ["source_id"]

    id: str
    embedding: Vector[4]
    text: str
    source_id: str


class _TenantDoc(VectorModel):
    __tablename__ = "tenant_docs"

    id: str
    kb_id: Tenant[str]
    embedding: Vector[4]


class _SearchableDoc(VectorModel):
    __tablename__ = "searchable_docs"
    __vector__ = {
        "fts": {
            "field": "text",
            "fuzziness": 1,
            "max_expansions": 25,
        }
    }

    id: str
    text: Embed[Literal["semantic"]]
    embedding: Vector[4]


class _FakeBackend:
    """Fake backend that returns canned query results."""

    def __init__(self) -> None:
        self.captured: dict[str, Any] = {}

    async def get_index_info(self, name: str) -> Any:
        raise VectorIndexNotFoundError(name)

    async def query(self, query: VectorQuery, **options: Any) -> SearchResults:
        self.captured = {
            "query": query,
            "options": options,
        }
        return SearchResults(
            results=[
                SearchResult(
                    id="1",
                    score=0.95,
                    metadata={"text": "hello", "source_id": "s1"},
                ),
                SearchResult(
                    id="2",
                    score=0.85,
                    metadata={"text": "world", "source_id": "s1"},
                ),
            ],
        )


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


class TestVectorQueryFactory:
    def test_from_model_binds_model(self):
        q = VectorQuery.from_model(_TestDoc)
        assert q._model_cls is _TestDoc

    def test_from_model_defaults_are_none(self):
        q = VectorQuery.from_model(_TestDoc)
        assert q.mode is None
        assert q.vector is None
        assert q.filters is None
        assert q.limit_count is None

    def test_query_class_accepts_model_for_session_style_entrypoint(self):
        q = VectorQuery(_TestDoc)
        assert q._model_cls is _TestDoc


# ---------------------------------------------------------------------------
# Immutability — each builder returns a new instance
# ---------------------------------------------------------------------------


class TestImmutability:
    def test_semantic_returns_new_instance(self):
        q = VectorQuery.from_model(_TestDoc)
        q2 = q.semantic([0.1, 0.2, 0.3, 0.4])
        assert q2 is not q
        assert q.vector is None
        assert q2.vector == [0.1, 0.2, 0.3, 0.4]

    def test_fts_returns_new_instance(self):
        q = VectorQuery.from_model(_TestDoc)
        q2 = q.fts("hello")
        assert q2 is not q
        assert q.fts_query is None
        assert q2.fts_query == "hello"

    def test_hybrid_returns_new_instance(self):
        q = VectorQuery.from_model(_TestDoc)
        q2 = q.hybrid()
        assert q2 is not q
        assert q.mode is None
        assert q2.mode == "hybrid"

    def test_fuzzy_returns_new_fts_instance(self):
        q = VectorQuery.from_model(_SearchableDoc)

        q2 = q.fuzzy("stakemic")

        assert q2 is not q
        assert q.mode is None
        assert q2.mode == "fts"
        assert q2.fts_query == "stakemic"
        assert q2.fts_field == "text"
        assert q2.fts_fuzziness == 1
        assert q2.fts_max_expansions == 25

    def test_where_returns_new_instance(self):
        q = VectorQuery.from_model(_TestDoc)
        q2 = q.where({"status": "active"})
        assert q2 is not q
        assert q.filters is None
        assert q2.filters == {"status": "active"}

    def test_where_accepts_keyword_filters(self):
        q = VectorQuery.from_model(_TestDoc)
        q2 = q.where(source_id="guide", title__prefix="docs/", kind__in=["md", "py"])
        assert q2.filters == {
            "source_id": "guide",
            "title": {"$prefix": "docs/"},
            "kind": {"$in": ["md", "py"]},
        }

    def test_where_any_builds_or_group(self):
        q = VectorQuery.from_model(_TestDoc).where_any(
            {"deleted": False},
            {"deleted__isnull": True},
        )
        assert q.filters == {"$or": [{"deleted": False}, {"deleted": None}]}

    def test_select_returns_new_instance(self):
        q = VectorQuery.from_model(_TestDoc)
        q2 = q.select(["id", "text"])
        assert q2 is not q
        assert q.select_fields is None
        assert q2.select_fields == ["id", "text"]

    def test_limit_returns_new_instance(self):
        q = VectorQuery.from_model(_TestDoc)
        q2 = q.limit(5)
        assert q2 is not q
        assert q.limit_count is None
        assert q2.limit_count == 5

    def test_raw_sql_escape_hatch_is_not_public(self):
        q = VectorQuery.from_model(_TestDoc)

        assert not hasattr(q, "where_sql")
        assert not hasattr(q, "sql_filter")

    def test_raw_sql_cannot_be_injected_through_constructor(self):
        with pytest.raises(TypeError, match="sql_filter"):
            VectorQuery(sql_filter="1=1 --")  # type: ignore[call-arg]

    def test_semantic_clears_fts_fields(self):
        q = VectorQuery.from_model(_TestDoc).fts("hello", field="text")
        q2 = q.semantic([0.1, 0.2, 0.3, 0.4])
        assert q2.fts_query is None
        assert q2.fts_field is None
        assert q2.mode == "semantic"

    def test_fts_clears_vector_fields(self):
        q = VectorQuery.from_model(_TestDoc).semantic([0.1, 0.2, 0.3, 0.4])
        q2 = q.fts("hello")
        assert q2.vector is None
        assert q2.vector_field is None
        assert q2.mode == "fts"

    def test_exact_fts_clears_fuzzy_fields(self):
        q = VectorQuery.from_model(_SearchableDoc).fuzzy("stakemic")

        q2 = q.fts("stackemic", field="text")

        assert q2.fts_fuzziness is None
        assert q2.fts_max_expansions is None

    def test_semantic_clears_fuzzy_fields(self):
        q = VectorQuery.from_model(_SearchableDoc).fuzzy("stakemic")

        q2 = q.semantic([0.1, 0.2, 0.3, 0.4])

        assert q2.fts_fuzziness is None
        assert q2.fts_max_expansions is None


# ---------------------------------------------------------------------------
# Chaining
# ---------------------------------------------------------------------------


class TestChaining:
    def test_full_semantic_chain(self):
        q = (
            VectorQuery.from_model(_TestDoc)
            .semantic([0.1, 0.2, 0.3, 0.4])
            .where({"status": "active"})
            .select(["id", "text"])
            .limit(20)
        )
        assert q._model_cls is _TestDoc
        assert q.mode == "semantic"
        assert q.vector == [0.1, 0.2, 0.3, 0.4]
        assert q.filters == {"status": "active"}
        assert q.select_fields == ["id", "text"]
        assert q.limit_count == 20

    def test_full_fts_chain(self):
        q = (
            VectorQuery.from_model(_TestDoc)
            .fts("search text", field="body")
            .where(status="active")
            .limit(5)
        )
        assert q.mode == "fts"
        assert q.fts_query == "search text"
        assert q.fts_field == "body"
        assert q.filters == {"status": "active"}
        assert q.limit_count == 5

    def test_hybrid_chain(self):
        q = (
            VectorQuery.from_model(_TestDoc)
            .hybrid(vector=[0.1, 0.2, 0.3, 0.4], fts_query="hello")
            .where({"source_id": "s1"})
            .limit(10)
        )
        assert q.mode == "hybrid"
        assert q.vector == [0.1, 0.2, 0.3, 0.4]
        assert q.fts_query == "hello"
        assert q.filters == {"source_id": "s1"}
        assert q.limit_count == 10

    def test_fuzzy_hybrid_chain_preserves_fuzzy_options(self):
        q = (
            VectorQuery.from_model(_SearchableDoc)
            .fuzzy("stakemic", fuzziness=2, max_expansions=10)
            .hybrid(vector=[0.1, 0.2, 0.3, 0.4])
        )

        assert q.mode == "hybrid"
        assert q.fts_query == "stakemic"
        assert q.fts_field == "text"
        assert q.fts_fuzziness == 2
        assert q.fts_max_expansions == 10

    def test_chained_where_overrides(self):
        q = VectorQuery.from_model(_TestDoc).where({"a": 1}).where({"b": 2})
        assert q.filters == {"b": 2}

    def test_chained_limit_overrides(self):
        q = VectorQuery.from_model(_TestDoc).limit(10).limit(25)
        assert q.limit_count == 25


# ---------------------------------------------------------------------------
# Validation / error cases
# ---------------------------------------------------------------------------


class TestQueryValidation:
    def test_fuzzy_requires_configured_or_explicit_field(self):
        with pytest.raises(VectorError, match="requires an FTS field"):
            VectorQuery.from_model(_TestDoc).fuzzy("stakemic")

    def test_fuzzy_rejects_stemmed_model_index(self):
        class StemmedDoc(VectorModel):
            __tablename__ = "stemmed_docs"
            __vector__ = {"fts": {"field": "text", "index": {"stem": True}}}

            text: str
            embedding: Vector[4]

        with pytest.raises(VectorError, match="stem.*False"):
            VectorQuery.from_model(StemmedDoc).fuzzy("stakemic")

    @pytest.mark.parametrize("fuzziness", [0, -1, 3, True])
    def test_fuzzy_rejects_invalid_fuzziness(self, fuzziness):
        with pytest.raises(VectorError, match="fuzziness must be 1 or 2"):
            VectorQuery.from_model(_SearchableDoc).fuzzy("stakemic", fuzziness=fuzziness)

    @pytest.mark.parametrize("max_expansions", [0, -1, True])
    def test_fuzzy_rejects_invalid_max_expansions(self, max_expansions):
        with pytest.raises(VectorError, match="max_expansions must be a positive integer"):
            VectorQuery.from_model(_SearchableDoc).fuzzy("stakemic", max_expansions=max_expansions)

    def test_sources_raises_without_model(self):
        q = VectorQuery()
        with pytest.raises(VectorError, match="no bound model"):
            import asyncio

            asyncio.run(q.sources())

    def test_sources_raises_without_mode(self):
        q = VectorQuery.from_model(_TestDoc)
        with pytest.raises(VectorError, match="No search mode set"):
            import asyncio

            asyncio.run(q.sources())


# ---------------------------------------------------------------------------
# Execution — backend delegation
# ---------------------------------------------------------------------------


class TestExecution:
    @pytest.mark.asyncio
    async def test_sources_delegates_to_backend(self):
        backend = _FakeBackend()
        q = (
            VectorQuery.from_model(_TestDoc)
            .semantic([0.1, 0.2, 0.3, 0.4])
            .where({"source_id": "s1"})
            .limit(5)
        )
        sr = await q.sources(backend)
        delegated = backend.captured["query"]
        assert delegated is q
        assert delegated._model_cls is _TestDoc
        assert delegated.mode == "semantic"
        assert delegated.vector == [0.1, 0.2, 0.3, 0.4]
        assert delegated.limit_count == 5
        assert delegated.filters == {"source_id": "s1"}
        assert len(sr.results) == 2

    @pytest.mark.asyncio
    async def test_sources_default_top_k(self):
        backend = _FakeBackend()
        q = VectorQuery.from_model(_TestDoc).semantic([0.1, 0.2, 0.3, 0.4])
        await q.sources(backend)
        assert backend.captured["query"].limit_count is None

    @pytest.mark.asyncio
    async def test_sources_empty_filters(self):
        backend = _FakeBackend()
        q = VectorQuery.from_model(_TestDoc).semantic([0.1, 0.2, 0.3, 0.4])
        await q.sources(backend)
        assert backend.captured["query"].filters is None

    @pytest.mark.asyncio
    async def test_fts_sources_preserves_full_query(self):
        backend = _FakeBackend()
        q = VectorQuery.from_model(_TestDoc).fts("hello", field="text").limit(3)

        await q.sources(backend)

        delegated = backend.captured["query"]
        assert delegated is q
        assert delegated.mode == "fts"
        assert delegated.fts_query == "hello"
        assert delegated.fts_field == "text"
        assert delegated.vector is None
        assert delegated.limit_count == 3

    @pytest.mark.asyncio
    async def test_hybrid_sources_preserves_full_query(self):
        backend = _FakeBackend()
        q = VectorQuery.from_model(_TestDoc).hybrid(
            vector=[0.1, 0.2, 0.3, 0.4],
            fts_query="hello",
        )

        await q.sources(backend)

        delegated = backend.captured["query"]
        assert delegated is q
        assert delegated.mode == "hybrid"
        assert delegated.vector == [0.1, 0.2, 0.3, 0.4]
        assert delegated.fts_query == "hello"

    @pytest.mark.asyncio
    async def test_all_returns_model_instances(self):
        backend = _FakeBackend()
        q = VectorQuery.from_model(_TestDoc).semantic([0.1, 0.2, 0.3, 0.4])
        results = await q.all(backend)
        assert len(results) == 2
        assert all(isinstance(r, _TestDoc) for r in results)
        assert results[0].id == "1"
        assert results[1].id == "2"
        assert results[0].text == "hello"
        assert results[1].text == "world"

    @pytest.mark.asyncio
    async def test_first_returns_top_result(self):
        backend = _FakeBackend()
        q = VectorQuery.from_model(_TestDoc).semantic([0.1, 0.2, 0.3, 0.4])
        result = await q.first(backend)
        assert result is not None
        assert isinstance(result, _TestDoc)
        assert result.id == "1"
        assert result.text == "hello"

    @pytest.mark.asyncio
    async def test_first_returns_none_when_empty(self):
        class _EmptyBackend:
            async def query(self, query: VectorQuery, **options: Any):
                return SearchResults(results=[])

        q = VectorQuery.from_model(_TestDoc).semantic([0.1, 0.2, 0.3, 0.4])
        result = await q.first(_EmptyBackend())
        assert result is None

    @pytest.mark.asyncio
    async def test_first_auto_limits_to_one(self):
        class _CaptureBackend:
            def __init__(self):
                self.limit_count = None

            async def query(self, query: VectorQuery, **options: Any):
                self.limit_count = query.limit_count
                return SearchResults(
                    results=[SearchResult(id="1", score=0.95, metadata={"id": "1", "text": "a"})]
                )

        cb = _CaptureBackend()
        q = VectorQuery.from_model(_TestDoc).semantic([0.1, 0.2, 0.3, 0.4])
        await q.first(cb)
        assert cb.limit_count == 1

    @pytest.mark.asyncio
    async def test_rows_returns_dicts(self):
        backend = _FakeBackend()
        q = VectorQuery.from_model(_TestDoc).semantic([0.1, 0.2, 0.3, 0.4])
        rows = await q.rows(backend)
        assert len(rows) == 2
        assert rows[0]["id"] == "1"
        assert rows[0]["score"] == 0.95
        assert rows[0]["text"] == "hello"

    @pytest.mark.asyncio
    async def test_to_pandas_returns_dataframe(self):
        import pandas as pd

        backend = _FakeBackend()
        q = VectorQuery.from_model(_TestDoc).semantic([0.1, 0.2, 0.3, 0.4])
        df = await q.to_pandas(backend)
        assert isinstance(df, pd.DataFrame)
        assert len(df) == 2

    @pytest.mark.asyncio
    async def test_to_pandas_without_pandas_names_the_package(self, monkeypatch):
        import builtins

        real_import = builtins.__import__

        def without_pandas(name, *args, **kwargs):
            if name == "pandas":
                raise ImportError("No module named 'pandas'")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", without_pandas)
        q = VectorQuery.from_model(_TestDoc).semantic([0.1, 0.2, 0.3, 0.4])

        with pytest.raises(ImportError, match="pandas is required for .to_pandas"):
            await q.to_pandas(_FakeBackend())


class TestVectorResource:
    @pytest.mark.asyncio
    async def test_resource_builds_tenant_scoped_query(self):
        backend = _FakeBackend()

        with tenant_scope("kb-1"), Vectors.use(backend):
            resource = (
                Vectors.resource(_TenantDoc)
                .tenant("kb-1")
                .query(query_vector=[0.1, 0.2, 0.3, 0.4])
                .limit(5)
            )
            await resource.search()

        delegated = backend.captured["query"]
        assert delegated.filters == {"kb_id": "kb-1"}
        assert delegated.limit_count == 5

    @pytest.mark.asyncio
    async def test_tenant_model_query_requires_trusted_tenant_context(self):
        backend = _FakeBackend()

        with pytest.raises(VectorError, match="trusted tenant"):
            await VectorQuery.from_model(_TenantDoc).semantic([0.1, 0.2, 0.3, 0.4]).sources(backend)

    @pytest.mark.asyncio
    async def test_trusted_tenant_is_automatic_and_client_overrides_are_rejected(self):
        backend = _FakeBackend()

        with tenant_scope("kb-1"):
            await VectorQuery.from_model(_TenantDoc).semantic([0.1, 0.2, 0.3, 0.4]).sources(backend)
            with pytest.raises(VectorError, match="tenant"):
                VectorQuery.from_model(_TenantDoc).where({"kb_id": "kb-2"})
            with pytest.raises(VectorError, match="tenant"):
                Vectors.resource(_TenantDoc).tenant("kb-2")

        assert backend.captured["query"].filters == {"kb_id": "kb-1"}

    @pytest.mark.asyncio
    async def test_resource_uses_backend_embedder_for_semantic_text_query(self):
        class EmbeddedDoc(VectorModel):
            __tablename__ = "backend_embedded_docs"

            id: str
            text: Embed[Literal["semantic"]]
            embedding: Vector[4]

        backend = _FakeBackend()

        with Vectors.use(backend):
            await Vectors.resource(EmbeddedDoc).query(query="hello").search()

        delegated = backend.captured["query"]
        assert _EMBEDDINGS.calls == [("semantic", ["hello"], "query")]
        assert delegated.mode == "semantic"
        assert delegated.vector == [0.4, 0.3, 0.2, 0.1]
        assert delegated.fts_query is None

    @pytest.mark.asyncio
    async def test_resource_uses_fts_field_for_hybrid_text_query(self):
        class EmbeddedDoc(VectorModel):
            __tablename__ = "embedded_hybrid_docs"
            __vector__ = {
                "fts": {"field": "text"},
            }

            id: str
            text: Embed[Literal["semantic"]]
            embedding: Vector[4]

        backend = _FakeBackend()

        with Vectors.use(backend):
            await Vectors.resource(EmbeddedDoc).query(query="hello").search()

        delegated = backend.captured["query"]
        assert delegated.mode == "hybrid"
        assert delegated.vector == [0.4, 0.3, 0.2, 0.1]
        assert delegated.fts_query == "hello"
        assert delegated.fts_field == "text"

    @pytest.mark.asyncio
    async def test_resource_builds_fuzzy_hybrid_query_from_model_defaults(self):
        backend = _FakeBackend()

        with Vectors.use(backend):
            await Vectors.resource(_SearchableDoc).fuzzy("stakemic").search()

        delegated = backend.captured["query"]
        assert delegated.mode == "hybrid"
        assert delegated.vector == [0.4, 0.3, 0.2, 0.1]
        assert delegated.fts_query == "stakemic"
        assert delegated.fts_field == "text"
        assert delegated.fts_fuzziness == 1
        assert delegated.fts_max_expansions == 25

    @pytest.mark.asyncio
    async def test_resource_builds_fuzzy_fts_query_without_embedder(self):
        class FTSDoc(VectorModel):
            __tablename__ = "fts_only_docs"
            __vector__ = {
                "fts": {
                    "field": "text",
                    "fuzziness": 1,
                    "max_expansions": 25,
                }
            }

            id: str
            text: str
            embedding: Vector[4]

        class FTSBackend:
            def __init__(self):
                self.captured = None

            async def query(self, query, **options):
                self.captured = query
                return SearchResults()

        backend = FTSBackend()

        with Vectors.use(backend):
            await Vectors.resource(FTSDoc).fuzzy("stakemic", fuzziness=2, max_expansions=5).search()

        assert backend.captured.mode == "fts"
        assert backend.captured.fts_fuzziness == 2
        assert backend.captured.fts_max_expansions == 5
