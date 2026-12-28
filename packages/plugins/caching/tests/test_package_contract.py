from __future__ import annotations

import time

from stackemic.plugins.caching import (
    Cache,
    CacheEntry,
    InMemoryCache,
    generate_request_cache_key,
)


def test_package_exposes_target_class() -> None:
    assert Cache.__name__ == "Cache"


def test_in_memory_cache_expires_entries_after_ttl() -> None:
    cache = InMemoryCache()
    cache.set("short", CacheEntry(value="cached", created_at=time.time() - 2, ttl=1))

    assert cache.get("short") is None
    assert cache.size() == 0


def test_in_memory_cache_evicts_least_recently_used_entry() -> None:
    cache = InMemoryCache(max_size=2)
    cache.set("a", CacheEntry(value=1, created_at=time.time()))
    cache.set("b", CacheEntry(value=2, created_at=time.time()))
    assert cache.get("a") is not None

    cache.set("c", CacheEntry(value=3, created_at=time.time()))

    assert cache.get("a") is not None
    assert cache.get("b") is None
    assert cache.get("c") is not None


def test_request_cache_key_uses_path_and_sorted_query_params() -> None:
    first = generate_request_cache_key(
        "/articles",
        {"page": "2", "q": "stackemic"},
        prefix="api",
    )
    second = generate_request_cache_key(
        "articles",
        [("q", "stackemic"), ("page", "2")],
        prefix="api",
    )

    assert first == second
    assert first == "api:request:/articles?page=2&q=stackemic"
