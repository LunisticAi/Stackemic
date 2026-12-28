from __future__ import annotations

import math
from typing import Literal
from unittest.mock import AsyncMock

import pytest
from stackemic.embeddings import EmbeddingIdentity
from stackemic.vectors import (
    Embed,
    IndexInfo,
    Key,
    ScanPage,
    Scope,
    SearchResult,
    SearchResults,
    Vector,
    VectorCompatibilityError,
    VectorError,
    VectorModel,
    VectorResource,
    VectorSync,
    vector_schema_identity,
)


class LaneTermVector(VectorModel):
    __tablename__ = "lane_term_vectors"
    __vector__ = {"metric": "cosine"}

    term_id: Key[str]
    lane: Scope[str]
    text: Embed[Literal["semantic"]]
    vector: Vector[3]


def _identity(*, revision: str = "2026-08-13") -> EmbeddingIdentity:
    return EmbeddingIdentity(
        provider="test",
        model="lane-embedder",
        revision=revision,
        dimensions=3,
    )


class _Runtime:
    """Embedding runtime double with one provider named "semantic" and a fixed identity."""

    names = frozenset({"semantic"})

    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str], str]] = []

    def identity(self, name: str) -> EmbeddingIdentity:
        return _identity()

    async def embed(self, name: str, texts, *, role: str) -> list[list[float]]:
        self.calls.append((name, list(texts), role))
        return [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]][: len(texts)]


def _runtime() -> _Runtime:
    return _Runtime()


class TestStableScoreContract:
    @pytest.mark.parametrize("score", [math.nan, math.inf, -math.inf, -1.000001, 1.000001])
    def test_score_must_be_finite_and_bounded(self, score: float) -> None:
        with pytest.raises(ValueError, match=r"score must be finite and within \[-1, 1\]"):
            SearchResult(id="term", score=score)

    @pytest.mark.parametrize("score", [-1.0, 0.0, 0.6, 1.0])
    def test_score_accepts_contract_boundaries(self, score: float) -> None:
        assert SearchResult(id="term", score=score).score == score


class TestEmbeddingIdentityContract:
    def test_identity_fingerprint_is_stable_and_revision_sensitive(self) -> None:
        first = _identity()
        same = _identity()
        changed = _identity(revision="2026-08-14")

        assert first.fingerprint == same.fingerprint
        assert first.fingerprint != changed.fingerprint
        assert first.as_dict() == {
            "provider": "test",
            "model": "lane-embedder",
            "revision": "2026-08-13",
            "dimensions": 3,
            "query_prefix": "",
            "document_prefix": "",
            "normalize": False,
            "max_tokens": None,
            "fingerprint": first.fingerprint,
        }

    def test_schema_fingerprint_includes_embedding_identity(self) -> None:
        first = vector_schema_identity(LaneTermVector, _identity())
        changed = vector_schema_identity(
            LaneTermVector,
            _identity(revision="2026-08-14"),
        )

        assert first.metric == "cosine"
        assert first.fingerprint != changed.fingerprint


class TestModelBoundBatchSearch:
    @pytest.mark.asyncio
    async def test_search_many_embeds_and_queries_once_with_stable_order(self) -> None:
        backend = AsyncMock()
        runtime = _runtime()
        backend.query_many.return_value = [
            SearchResults(results=[SearchResult(id="subject", score=0.91)]),
            SearchResults(results=[SearchResult(id="status", score=0.84)]),
        ]
        resource = (
            VectorResource(LaneTermVector, backend=backend, embeddings=runtime)
            .where(lane="subjects")
            .select(["term_id", "lane", "text"])
            .limit(5)
        )

        results = await resource.search_many(texts=["person", "planned"])

        assert [result.results[0].id for result in results] == ["subject", "status"]
        assert runtime.calls == [("semantic", ["person", "planned"], "query")]
        queries = backend.query_many.await_args.args[0]
        assert [query.vector for query in queries] == [
            [1.0, 0.0, 0.0],
            [0.0, 1.0, 0.0],
        ]
        assert all(query.filters == {"lane": "subjects"} for query in queries)
        assert all(query.select_fields == ["term_id", "lane", "text"] for query in queries)
        assert all(query.limit_count == 5 for query in queries)

    @pytest.mark.asyncio
    async def test_search_many_rejects_ambiguous_inputs(self) -> None:
        resource = VectorResource(LaneTermVector, backend=AsyncMock())

        with pytest.raises(ValueError, match="exactly one of texts or vectors"):
            await resource.search_many(texts=["one"], vectors=[[1.0, 0.0, 0.0]])

    @pytest.mark.asyncio
    async def test_search_many_empty_input_performs_no_backend_operation(self) -> None:
        backend = AsyncMock()
        resource = VectorResource(LaneTermVector, backend=backend)

        assert await resource.search_many(texts=[]) == []
        assert await resource.search_many(vectors=[]) == []

        backend.query_many.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_search_many_rejects_vector_dimension_mismatch_before_query(self) -> None:
        backend = AsyncMock()
        resource = VectorResource(LaneTermVector, backend=backend)

        with pytest.raises(VectorError, match="expected 3, got 2"):
            await resource.search_many(vectors=[[1.0, 0.0]])

        backend.query_many.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_search_many_rejects_backend_cardinality_mismatch(self) -> None:
        backend = AsyncMock()
        backend.query_many.return_value = [SearchResults()]
        resource = VectorResource(LaneTermVector, backend=backend)

        with pytest.raises(VectorError, match="result count"):
            await resource.search_many(vectors=[[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]])


class TestModelBoundScanExport:
    @pytest.mark.asyncio
    async def test_export_uses_one_snapshot_until_cursor_exhaustion(self) -> None:
        backend = AsyncMock()
        backend.scan_rows.side_effect = [
            ScanPage(
                items=[
                    {
                        "term_id": "one",
                        "lane": "subjects",
                        "text": "person",
                        "vector": [1.0, 0.0, 0.0],
                    }
                ],
                next_cursor="1",
                snapshot="42",
            ),
            ScanPage(
                items=[
                    {
                        "term_id": "two",
                        "lane": "subjects",
                        "text": "name",
                        "vector": [0.0, 1.0, 0.0],
                    }
                ],
                next_cursor=None,
                snapshot="42",
            ),
        ]
        resource = VectorResource(LaneTermVector, backend=backend).where(lane="subjects")

        rows = await resource.export(page_size=1)

        assert [row.term_id for row in rows] == ["one", "two"]
        assert backend.scan_rows.await_args_list[0].kwargs["snapshot"] is None
        assert backend.scan_rows.await_args_list[1].kwargs["snapshot"] == "42"
        assert backend.scan_rows.await_args_list[1].kwargs["cursor"] == "1"


class TestSchemaCompatibility:
    def _compatible_info(self) -> IndexInfo:
        embedding = _identity()
        schema = vector_schema_identity(LaneTermVector, embedding)
        return IndexInfo(
            name="lane_term_vectors",
            dimension=3,
            metric="cosine",
            config={
                "schema_fingerprint": schema.fingerprint,
                "embedding_fingerprint": embedding.fingerprint,
                "actual_vector_field": "vector",
                "actual_field_names": ["id", "lane", "term_id", "text", "vector"],
                "actual_field_types": {
                    "id": "str",
                    "lane": "str",
                    "term_id": "str",
                    "text": "str",
                    "vector": "vector<float32,3>",
                },
            },
        )

    @pytest.mark.asyncio
    async def test_existing_index_rejects_schema_fingerprint_mismatch(self) -> None:
        backend = AsyncMock()
        expected = vector_schema_identity(LaneTermVector, _identity())
        backend.get_index_info.return_value = type(
            "Info",
            (),
            {
                "dimension": 3,
                "metric": "cosine",
                "config": {"schema_fingerprint": "stale"},
            },
        )()

        with pytest.raises(VectorCompatibilityError, match="schema fingerprint"):
            await VectorSync(backend, _runtime()).ensure_schema(LaneTermVector)

        assert expected.fingerprint != "stale"
        backend.create_index.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("mutation", "message"),
        [
            (lambda info: setattr(info, "dimension", 4), "dimension mismatch"),
            (lambda info: setattr(info, "metric", "l2"), "metric mismatch"),
            (
                lambda info: info.config.__setitem__("embedding_fingerprint", "stale"),
                "embedding fingerprint mismatch",
            ),
            (
                lambda info: info.config.__setitem__("actual_vector_field", "other"),
                "vector field mismatch",
            ),
            (
                lambda info: info.config.__setitem__("actual_field_names", ["id", "vector"]),
                "index fields mismatch",
            ),
            (
                lambda info: info.config["actual_field_types"].__setitem__("lane", "int"),
                "field types mismatch",
            ),
        ],
    )
    async def test_existing_index_rejects_each_compatibility_mismatch(
        self,
        mutation: object,
        message: str,
    ) -> None:
        backend = AsyncMock()
        info = self._compatible_info()
        mutation(info)  # type: ignore[operator]
        backend.get_index_info.return_value = info

        with pytest.raises(VectorCompatibilityError, match=message):
            await VectorSync(backend, _runtime()).ensure_schema(LaneTermVector)

    @pytest.mark.asyncio
    async def test_existing_index_accepts_complete_exact_identity(self) -> None:
        backend = AsyncMock()
        backend.get_index_info.return_value = self._compatible_info()

        await VectorSync(backend, _runtime()).ensure_schema(LaneTermVector)

        backend.create_index.assert_not_awaited()
