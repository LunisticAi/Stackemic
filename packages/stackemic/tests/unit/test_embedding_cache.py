from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from stackemic.embeddings import (
    DeterministicEmbedder,
    EmbeddingCache,
    EmbeddingRuntime,
    MemoryEmbeddingCache,
    SQLiteEmbeddingCache,
)

_A = ("fingerprint", "query", "a")
_B = ("fingerprint", "query", "b")
_C = ("fingerprint", "document", "a")


class CountingEmbedder(DeterministicEmbedder):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.texts: list[str] = []

    def embed(self, texts):
        self.texts.extend(texts)
        return super().embed(texts)


def test_both_caches_implement_the_protocol(tmp_path: Path) -> None:
    assert isinstance(MemoryEmbeddingCache(), EmbeddingCache)
    assert isinstance(SQLiteEmbeddingCache(tmp_path / "cache.db"), EmbeddingCache)


def test_memory_cache_evicts_the_least_recently_used_vector() -> None:
    cache = MemoryEmbeddingCache(2)
    cache.put_many({_A: (1.0,), _B: (2.0,)})
    cache.get_many([_A])
    cache.put_many({_C: (3.0,)})

    assert cache.get_many([_A, _B, _C]) == {_A: (1.0,), _C: (3.0,)}


def test_memory_cache_with_zero_entries_stores_nothing() -> None:
    cache = MemoryEmbeddingCache(0)
    cache.put_many({_A: (1.0,)})

    assert cache.get_many([_A]) == {}


def test_sqlite_cache_returns_the_exact_vector_after_a_restart(tmp_path: Path) -> None:
    vector = (0.1, 1 / 3, -2.5e-12)
    first = SQLiteEmbeddingCache(tmp_path / "cache.db")
    first.put_many({_A: vector})
    first.close()

    second = SQLiteEmbeddingCache(tmp_path / "cache.db")

    assert second.get_many([_A, _B]) == {_A: vector}
    second.close()


def test_sqlite_cache_keeps_the_most_recently_used_vectors(tmp_path: Path) -> None:
    cache = SQLiteEmbeddingCache(tmp_path / "cache.db", max_entries=2)
    cache.put_many({_A: (1.0,)})
    cache.put_many({_B: (2.0,)})
    cache.get_many([_A])
    cache.put_many({_C: (3.0,)})

    assert set(cache.get_many([_A, _B, _C])) == {_A, _C}
    assert len(cache) == 2
    cache.close()


def test_sqlite_cache_with_zero_entries_stores_nothing(tmp_path: Path) -> None:
    cache = SQLiteEmbeddingCache(tmp_path / "cache.db", max_entries=0)
    cache.put_many({_A: (1.0,)})

    assert cache.get_many([_A]) == {}
    cache.close()


@pytest.mark.parametrize("value", [-1, True, 1.5])
def test_max_entries_is_validated(tmp_path: Path, value: object) -> None:
    with pytest.raises(ValueError, match="max_entries"):
        MemoryEmbeddingCache(value)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="max_entries"):
        SQLiteEmbeddingCache(tmp_path / "cache.db", max_entries=value)  # type: ignore[arg-type]


def test_a_runtime_with_a_sqlite_cache_does_not_embed_again_after_a_restart(
    tmp_path: Path,
) -> None:
    path = tmp_path / "cache.db"
    first_embedder = CountingEmbedder(3)
    first = EmbeddingRuntime({"semantic": first_embedder}, cache=SQLiteEmbeddingCache(path))
    vectors = asyncio.run(first.embed("semantic", ["a", "b"], role="document"))
    asyncio.run(first.stop())

    second_embedder = CountingEmbedder(3)
    second = EmbeddingRuntime({"semantic": second_embedder}, cache=SQLiteEmbeddingCache(path))
    again = asyncio.run(second.embed("semantic", ["a", "b", "c"], role="document"))
    asyncio.run(second.stop())

    assert first_embedder.texts == ["a", "b"]
    assert second_embedder.texts == ["c"]
    assert again[:2] == vectors
    assert second.stats().by_embedding["semantic"].cache_hits == 2
