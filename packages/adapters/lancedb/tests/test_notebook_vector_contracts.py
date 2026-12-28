from __future__ import annotations

import math
from typing import Literal
from unittest.mock import MagicMock

import pytest
from stackemic.adapters.lancedb.backend import LanceDBVectorBackend
from stackemic.embeddings import DeterministicEmbedder
from stackemic.vectors import (
    Embed,
    Key,
    Vector,
    VectorDimensionMismatchError,
    VectorError,
    VectorModel,
)
from stackemic.vectors.query import VectorQuery


class LaneTermVector(VectorModel):
    __tablename__ = "lane_term_vectors"

    term_id: Key[str]
    text: Embed[Literal["semantic"]]
    vector: Vector[2]


@pytest.mark.asyncio
async def test_cosine_score_is_exact_similarity_and_higher_is_better(tmp_path) -> None:
    backend = LanceDBVectorBackend(uri=str(tmp_path / "lancedb"))
    await backend.create_index(
        "lane_term_vectors",
        2,
        metric="cosine",
        vector_column="vector",
        upsert_key="term_id",
    )
    await backend.upsert_vectors(
        "lane_term_vectors",
        [
            {
                "id": "same",
                "term_id": "same",
                "text": "same",
                "score": 7,
                "vector": [1.0, 0.0],
            },
            {
                "id": "orthogonal",
                "term_id": "orthogonal",
                "text": "orthogonal",
                "vector": [0.0, 1.0],
            },
            {"id": "opposite", "term_id": "opposite", "text": "opposite", "vector": [-1.0, 0.0]},
        ],
    )

    results = await backend.query(
        VectorQuery.from_model(LaneTermVector).semantic([1.0, 0.0]).limit(3)
    )

    assert [(result.id, result.score) for result in results.results] == [
        ("same", 1.0),
        ("orthogonal", 0.0),
        ("opposite", -1.0),
    ]
    assert [result.raw_score for result in results.results] == [0.0, 1.0, 2.0]
    assert all(result.metric == "cosine" for result in results.results)
    assert all(result.score_kind == "cosine_similarity" for result in results.results)
    assert results.results[0].metadata["score"] == 7


@pytest.mark.asyncio
async def test_query_many_uses_one_correlated_multi_vector_search(tmp_path) -> None:
    backend = LanceDBVectorBackend(uri=str(tmp_path / "lancedb"))
    await backend.create_index(
        "lane_term_vectors",
        2,
        metric="cosine",
        vector_column="vector",
        upsert_key="term_id",
    )
    await backend.upsert_vectors(
        "lane_term_vectors",
        [
            {"id": "x", "term_id": "x", "text": "x", "vector": [1.0, 0.0]},
            {"id": "y", "term_id": "y", "text": "y", "vector": [0.0, 1.0]},
        ],
    )
    queries = [
        VectorQuery.from_model(LaneTermVector).semantic([1.0, 0.0]).limit(1),
        VectorQuery.from_model(LaneTermVector).semantic([0.0, 1.0]).limit(1),
    ]

    table = backend.table("lane_term_vectors")
    search = MagicMock(wraps=table.search)
    backend.table = MagicMock(return_value=table)  # type: ignore[method-assign]
    table.search = search

    results = await backend.query_many(queries)

    assert [group.results[0].id for group in results] == ["x", "y"]
    assert [group.results[0].score for group in results] == [1.0, 1.0]
    search.assert_called_once()


@pytest.mark.asyncio
async def test_scan_pages_remain_on_first_page_snapshot(tmp_path) -> None:
    backend = LanceDBVectorBackend(uri=str(tmp_path / "lancedb"))
    await backend.create_index(
        "lane_term_vectors",
        2,
        metric="cosine",
        vector_column="vector",
        upsert_key="term_id",
    )
    await backend.upsert_vectors(
        "lane_term_vectors",
        [
            {"id": "a", "term_id": "a", "text": "a", "vector": [1.0, 0.0]},
            {"id": "b", "term_id": "b", "text": "b", "vector": [0.0, 1.0]},
        ],
    )

    first = await backend.scan_rows(
        "lane_term_vectors",
        filters={},
        fields=["term_id", "text", "vector"],
        page_size=1,
        cursor=None,
        snapshot=None,
    )
    await backend.upsert_vectors(
        "lane_term_vectors",
        [{"id": "c", "term_id": "c", "text": "c", "vector": [-1.0, 0.0]}],
    )
    second = await backend.scan_rows(
        "lane_term_vectors",
        filters={},
        fields=["term_id", "text", "vector"],
        page_size=1,
        cursor=first.next_cursor,
        snapshot=first.snapshot,
    )

    assert first.snapshot == second.snapshot
    assert first.next_cursor is not None
    assert second.next_cursor is None
    assert {first.items[0]["term_id"], second.items[0]["term_id"]} == {"a", "b"}


@pytest.mark.asyncio
async def test_scan_cursor_rejects_tampering_and_request_mismatch(tmp_path) -> None:
    backend = LanceDBVectorBackend(uri=str(tmp_path / "lancedb"))
    await backend.create_index(
        "lane_term_vectors",
        2,
        metric="cosine",
        vector_column="vector",
        upsert_key="term_id",
    )
    await backend.upsert_vectors(
        "lane_term_vectors",
        [
            {"id": "a", "term_id": "a", "text": "a", "vector": [1.0, 0.0]},
            {"id": "b", "term_id": "b", "text": "b", "vector": [0.0, 1.0]},
        ],
    )
    first = await backend.scan_rows(
        "lane_term_vectors",
        filters={},
        fields=["term_id"],
        page_size=1,
        cursor=None,
        snapshot=None,
    )
    assert first.next_cursor is not None
    cursor = first.next_cursor
    tampered = ("A" if cursor[0] != "A" else "B") + cursor[1:]

    with pytest.raises(VectorError, match="Invalid vector scan cursor"):
        await backend.scan_rows(
            "lane_term_vectors",
            filters={},
            fields=["term_id"],
            page_size=1,
            cursor=tampered,
            snapshot=first.snapshot,
        )
    with pytest.raises(VectorError, match="requested scan"):
        await backend.scan_rows(
            "lane_term_vectors",
            filters={"term_id": "a"},
            fields=["term_id"],
            page_size=1,
            cursor=cursor,
            snapshot=first.snapshot,
        )
    with pytest.raises(VectorError, match="requested snapshot"):
        await backend.scan_rows(
            "lane_term_vectors",
            filters={},
            fields=["term_id"],
            page_size=1,
            cursor=cursor,
            snapshot="999",
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("vector", "error"),
    [
        ([0.0, 0.0], VectorError),
        ([math.nan, 0.0], VectorError),
        ([1.0], VectorDimensionMismatchError),
    ],
)
async def test_query_rejects_invalid_cosine_vectors(tmp_path, vector, error) -> None:
    backend = LanceDBVectorBackend(uri=str(tmp_path / "lancedb"))
    await backend.create_index(
        "lane_term_vectors",
        2,
        metric="cosine",
        vector_column="vector",
        upsert_key="term_id",
    )

    with pytest.raises(error):
        await backend.query(VectorQuery.from_model(LaneTermVector).semantic(vector))


def test_embedding_identity_contains_exact_revision_and_fingerprint() -> None:
    embedding = DeterministicEmbedder(dimensions=3)

    identity = embedding.identity

    assert identity.provider == "stackemic"
    assert identity.model == "deterministic-sha256"
    assert identity.revision == "1"
    assert identity.dimensions == 3
    assert len(identity.fingerprint) == 64
