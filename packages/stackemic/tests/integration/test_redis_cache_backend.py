from __future__ import annotations

import os
import time

import pytest
from stackemic.plugins.caching import CacheEntry, RedisCache

from tools.optional_test_requirements import require_or_skip


@pytest.mark.integration
def test_redis_cache_backend_round_trip_and_invalidation() -> None:
    redis_url = os.environ.get("REDIS_URL")
    if not redis_url:
        require_or_skip("REDIS_URL is required for redis cache integration coverage")

    import redis

    client = redis.Redis.from_url(redis_url)
    cache = RedisCache(client, namespace=f"stackemic-test-{os.getpid()}")
    cache.clear()

    cache.set(
        "article:1",
        CacheEntry(value={"title": "cached"}, created_at=time.time(), tags={"old"}),
    )
    cache.set(
        "article:1",
        CacheEntry(
            value={"title": "updated"},
            created_at=time.time(),
            tags={"articles"},
        ),
    )

    entry = cache.get("article:1")
    assert entry is not None
    assert entry.value == {"title": "updated"}
    assert cache.invalidate_tags({"old"}) == 0
    assert cache.get("article:1") is not None

    assert cache.invalidate_tags({"articles"}) == 1
    assert cache.get("article:1") is None
