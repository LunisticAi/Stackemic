from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from stackemic.adapters.sqlite_vectors import search
from stackemic.adapters.sqlite_vectors.backend import SQLiteVectorBackend
from stackemic.adapters.sqlite_vectors.search import SearchCache
from stackemic.vectors import Vector, VectorError, VectorModel
from stackemic.vectors.query import VectorQuery

DIMENSION = 16


class Point(VectorModel):
    __tablename__ = "points"

    id: str
    bucket: int
    vector: Vector[16]


def _vectors(count: int, seed: int = 7) -> np.ndarray:
    """Random vectors with duplicates, near duplicates and very different lengths."""

    random = np.random.default_rng(seed)
    vectors = random.normal(size=(count, DIMENSION)).astype("<f4")
    vectors[count // 4 : count // 3] = vectors[0]
    vectors[count // 3 : count // 2] = vectors[1] + random.normal(
        scale=1e-6, size=(count // 2 - count // 3, DIMENSION)
    )
    vectors[count // 2 :: 7] *= np.float32(1e18)
    vectors[count // 2 + 1 :: 7] *= np.float32(1e-18)
    return vectors


def _brute_force(metric: str, vectors: np.ndarray, query: np.ndarray, limit: int) -> list[str]:
    rows, wanted = vectors.astype(np.float64), query.astype(np.float64)
    if metric == "l2":
        distances = np.add.reduce((rows - wanted) ** 2, axis=1)
    else:
        distances = -np.add.reduce(rows * wanted, axis=1)
        if metric == "cosine":
            norms = np.sqrt(np.add.reduce(rows * rows, axis=1))
            distances = distances / (norms * np.sqrt(np.add.reduce(wanted * wanted)))
            distances = 1.0 + distances
        else:
            distances = 1.0 + distances
    order = np.lexsort((np.arange(len(rows)), distances))
    return [str(number) for number in order[:limit]]


async def _fill(backend: SQLiteVectorBackend, metric: str, vectors: np.ndarray) -> None:
    await backend.create_index("points", DIMENSION, metric)
    await backend.upsert_vectors(
        "points",
        (
            {"id": str(number), "bucket": number % 10, "vector": vector.tolist()}
            for number, vector in enumerate(vectors)
        ),
    )


async def _search(
    backend: SQLiteVectorBackend, vector: np.ndarray, limit: int, **where: Any
) -> Any:
    query = VectorQuery.from_model(Point).semantic(vector.tolist()).limit(limit)
    results = await backend.query(query.where(where) if where else query)
    return [result.id for result in results.results]


@pytest.mark.parametrize("metric", ["cosine", "l2", "dot"])
@pytest.mark.parametrize("cache_bytes", [0, 40_000, 64 * 1024 * 1024])
async def test_the_nearest_rows_are_the_rows_of_a_brute_force_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, metric: str, cache_bytes: int
) -> None:
    monkeypatch.setattr(search, "_MAX_BLOCK_ROWS", 256)
    backend = SQLiteVectorBackend(tmp_path / "vectors.db", cache_bytes=cache_bytes)
    vectors = _vectors(3_000)
    await _fill(backend, metric, vectors)

    for query in (vectors[0], vectors[1], *_vectors(8, seed=3)[2:]):
        for limit in (1, 10, 700):
            expected = _brute_force(metric, vectors, query, limit)
            assert await _search(backend, query, limit) == expected


@pytest.mark.parametrize("where", [{"bucket": 3}, {"bucket": [1, 2, 3, 4]}])
async def test_a_filtered_search_is_exact(
    backend: SQLiteVectorBackend, monkeypatch: pytest.MonkeyPatch, where: dict[str, Any]
) -> None:
    monkeypatch.setattr(search, "_MAX_BLOCK_ROWS", 256)
    vectors = _vectors(3_000)
    await _fill(backend, "cosine", vectors)
    buckets = where["bucket"] if isinstance(where["bucket"], list) else [where["bucket"]]
    numbers = np.flatnonzero(np.isin(np.arange(3_000) % 10, buckets))

    for _ in range(2):  # the second search reads the cache
        found = await _search(backend, vectors[5], 20, **where)
        local = _brute_force("cosine", vectors[numbers], vectors[5], 20)
        assert found == [str(numbers[int(position)]) for position in local]


async def test_a_search_after_each_write_sees_that_write(backend: SQLiteVectorBackend) -> None:
    vectors = _vectors(600)[:200]
    await _fill(backend, "l2", vectors)

    for number in range(0, 200, 20):
        moved = vectors[number] + 5
        await backend.upsert_vectors(
            "points", [{"id": str(number), "bucket": 0, "vector": moved.tolist()}]
        )
        assert (await _search(backend, moved, 1)) == [str(number)]
        await backend.delete_vectors("points", [str(number)])
        assert (await _search(backend, moved, 1)) != [str(number)]


async def test_a_search_stays_exact_after_most_rows_were_replaced(tmp_path: Path) -> None:
    backend = SQLiteVectorBackend(tmp_path / "vectors.db", snapshot_retention=timedelta(0))
    vectors = _vectors(600)
    await _fill(backend, "cosine", vectors)
    for round_number in range(4):
        rows = [
            {"id": str(number), "bucket": 1, "vector": vectors[number].tolist()}
            for number in range(round_number, 600, 2)
        ]
        await backend.upsert_vectors("points", rows)

    found = set(await _search(backend, vectors[2], 5))
    assert found == set(_brute_force("cosine", vectors, vectors[2], 5))


async def test_the_cache_stays_below_its_limit_and_keeps_a_stable_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(search, "_MAX_BLOCK_ROWS", 256)
    limit = 120_000  # the vectors of the index need about 230,000 bytes
    backend = SQLiteVectorBackend(tmp_path / "vectors.db", cache_bytes=limit)
    vectors = _vectors(3_000)
    await _fill(backend, "cosine", vectors)
    reads = []
    original = search.VectorReader._to_block
    monkeypatch.setattr(
        search.VectorReader,
        "_to_block",
        lambda self, rows: reads.append(len(rows)) or original(self, rows),
    )

    for _ in range(3):
        await _search(backend, vectors[0], 5)
        assert 0 < backend._cache.size <= limit
    first, later = 3_000, sum(reads) - 3_000
    assert 0 < later < 2 * first


async def test_a_dropped_index_leaves_the_cache(backend: SQLiteVectorBackend) -> None:
    vectors = _vectors(100)
    await _fill(backend, "cosine", vectors)
    await _search(backend, vectors[0], 1)
    assert backend._cache.size > 0

    await backend.delete_index("points")
    assert backend._cache.size == 0
    await _fill(backend, "cosine", vectors[::-1].copy())
    assert await _search(backend, vectors[2], 1) == ["97"]


async def test_vectors_must_fit_in_float32(backend: SQLiteVectorBackend) -> None:
    await backend.create_index("points", DIMENSION, "cosine")

    for value, message in ((1e300, "fit in float32"), (1e-300, "non-zero norm in float32")):
        with pytest.raises(VectorError, match=message):
            await backend.upsert_vectors("points", [[value] * DIMENSION])


async def test_a_batch_reads_each_block_once(
    backend: SQLiteVectorBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    vectors = _vectors(500)
    await _fill(backend, "cosine", vectors)
    blocks = []
    original = search.VectorReader._to_block
    monkeypatch.setattr(
        search.VectorReader,
        "_to_block",
        lambda self, rows: blocks.append(1) or original(self, rows),
    )
    queries = [
        VectorQuery.from_model(Point).semantic(vector.tolist()).limit(3) for vector in vectors[:20]
    ]

    results = await backend.query_many(queries)

    assert blocks == [1]
    for vector, group in zip(vectors, results):
        assert [item.id for item in group.results] == _brute_force("cosine", vectors, vector, 3)


def test_the_cache_does_not_replace_entries_of_the_running_search() -> None:
    cache = SearchCache(100)
    first = cache.start()
    cache.put(("a",), "a", 60, search=first)
    cache.put(("b",), "b", 60, search=first)
    assert (cache.get(("a",)), cache.get(("b",)), cache.size) == ("a", None, 60)

    second = cache.start()
    cache.put(("b",), "b", 60, search=second)
    assert (cache.get(("a",)), cache.get(("b",)), cache.size) == (None, "b", 60)
