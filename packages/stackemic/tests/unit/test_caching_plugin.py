"""Tests for the Caching Plugin."""

from __future__ import annotations

import threading
import time
from typing import Dict, List

import pytest
from stackemic import BaseModel, Stack, Stackemic
from stackemic.plugins.caching import (
    Cache,
    CacheBackend,
    CacheEntry,
    InMemoryCache,
    cached,
    generate_cache_key,
)
from stackemic.tooling.testing.helpers import testing_database_for


class TestCacheEntry:
    """Tests for CacheEntry dataclass."""

    def test_entry_creation(self):
        """CacheEntry should store value and metadata."""
        entry = CacheEntry(value="test", created_at=1000.0, ttl=60.0)
        assert entry.value == "test"
        assert entry.created_at == 1000.0
        assert entry.ttl == 60.0
        assert entry.tags == set()

    def test_entry_with_tags(self):
        """CacheEntry should support tags for invalidation."""
        entry = CacheEntry(
            value="test",
            created_at=1000.0,
            ttl=60.0,
            tags={"users", "profile"},
        )
        assert entry.tags == {"users", "profile"}

    def test_expires_at(self):
        """expires_at should return correct expiration timestamp."""
        entry = CacheEntry(value="test", created_at=1000.0, ttl=60.0)
        assert entry.expires_at == 1060.0

    def test_expires_at_no_ttl(self):
        """expires_at should return None when no TTL set."""
        entry = CacheEntry(value="test", created_at=1000.0, ttl=None)
        assert entry.expires_at is None

    def test_is_expired_false(self):
        """is_expired should return False before expiration."""
        entry = CacheEntry(value="test", created_at=1000.0, ttl=60.0)
        assert entry.is_expired(now=1030.0) is False

    def test_is_expired_true(self):
        """is_expired should return True after expiration."""
        entry = CacheEntry(value="test", created_at=1000.0, ttl=60.0)
        assert entry.is_expired(now=1070.0) is True

    def test_is_expired_no_ttl(self):
        """is_expired should return False when no TTL set."""
        entry = CacheEntry(value="test", created_at=1000.0, ttl=None)
        assert entry.is_expired(now=9999999.0) is False


class TestInMemoryCache:
    """Tests for InMemoryCache backend."""

    def test_set_and_get(self):
        """Should store and retrieve values."""
        cache = InMemoryCache()
        entry = CacheEntry(value="hello", created_at=time.time())
        cache.set("key1", entry)

        retrieved = cache.get("key1")
        assert retrieved is not None
        assert retrieved.value == "hello"

    def test_get_missing_key(self):
        """Should return None for missing keys."""
        cache = InMemoryCache()
        assert cache.get("nonexistent") is None

    def test_delete(self):
        """Should delete entries."""
        cache = InMemoryCache()
        entry = CacheEntry(value="hello", created_at=time.time())
        cache.set("key1", entry)

        assert cache.delete("key1") is True
        assert cache.get("key1") is None

    def test_delete_missing_key(self):
        """Should return False when deleting missing key."""
        cache = InMemoryCache()
        assert cache.delete("nonexistent") is False

    def test_clear(self):
        """Should clear all entries."""
        cache = InMemoryCache()
        for i in range(5):
            cache.set(f"key{i}", CacheEntry(value=i, created_at=time.time()))

        cache.clear()
        assert cache.size() == 0

    def test_expiration(self):
        """Should return None for expired entries."""
        cache = InMemoryCache()
        entry = CacheEntry(value="hello", created_at=time.time() - 100, ttl=50)
        cache.set("key1", entry)

        # Entry should be expired
        assert cache.get("key1") is None

    def test_default_ttl(self):
        """Should apply default TTL when entry has no TTL."""
        cache = InMemoryCache(default_ttl=30)
        entry = CacheEntry(value="hello", created_at=time.time())
        cache.set("key1", entry)

        retrieved = cache.get("key1")
        assert retrieved is not None
        assert retrieved.ttl == 30

    def test_max_size_eviction(self):
        """Should evict oldest entries when at max size."""
        cache = InMemoryCache(max_size=3)

        for i in range(5):
            cache.set(f"key{i}", CacheEntry(value=i, created_at=time.time()))
            time.sleep(0.01)  # Ensure different access times

        assert cache.size() <= 3
        # Newest entries should still be there
        assert cache.get("key4") is not None

    def test_tag_invalidation(self):
        """Should invalidate entries by tags."""
        cache = InMemoryCache()

        # Add entries with tags
        cache.set(
            "user:1",
            CacheEntry(value="user1", created_at=time.time(), tags={"users"}),
        )
        cache.set(
            "user:2",
            CacheEntry(value="user2", created_at=time.time(), tags={"users"}),
        )
        cache.set(
            "article:1",
            CacheEntry(value="article1", created_at=time.time(), tags={"articles"}),
        )

        # Invalidate users tag
        count = cache.invalidate_tags({"users"})
        assert count == 2
        assert cache.get("user:1") is None
        assert cache.get("user:2") is None
        assert cache.get("article:1") is not None

    def test_tag_invalidation_multiple_tags(self):
        """Should invalidate entries with any of multiple tags."""
        cache = InMemoryCache()

        cache.set(
            "item:1",
            CacheEntry(value="1", created_at=time.time(), tags={"a", "b"}),
        )
        cache.set(
            "item:2",
            CacheEntry(value="2", created_at=time.time(), tags={"b", "c"}),
        )
        cache.set(
            "item:3",
            CacheEntry(value="3", created_at=time.time(), tags={"c", "d"}),
        )

        # Invalidate tags a and c
        count = cache.invalidate_tags({"a", "c"})
        assert count == 3  # All items have either a or c

    def test_cleanup_expired(self):
        """Should remove all expired entries."""
        cache = InMemoryCache()

        # Add mix of expired and valid entries
        now = time.time()
        cache.set("expired1", CacheEntry(value="1", created_at=now - 100, ttl=50))
        cache.set("expired2", CacheEntry(value="2", created_at=now - 100, ttl=50))
        cache.set("valid1", CacheEntry(value="3", created_at=now, ttl=300))

        count = cache.cleanup_expired()
        assert count == 2
        assert cache.size() == 1
        assert cache.get("valid1") is not None

    def test_thread_safety(self):
        """Should be thread-safe for concurrent access."""
        cache = InMemoryCache()
        errors: List[Exception] = []

        def writer():
            try:
                for i in range(100):
                    cache.set(
                        f"key{i}",
                        CacheEntry(value=i, created_at=time.time(), ttl=60),
                    )
            except Exception as e:
                errors.append(e)

        def reader():
            try:
                for i in range(100):
                    cache.get(f"key{i}")
            except Exception as e:
                errors.append(e)

        threads = [
            threading.Thread(target=writer),
            threading.Thread(target=writer),
            threading.Thread(target=reader),
            threading.Thread(target=reader),
        ]

        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(errors) == 0


class TestCacheKeyGeneration:
    """Tests for cache key generation."""

    def test_simple_key(self):
        """Should generate key from function name and args."""

        def get_user(id: int):
            pass

        key = generate_cache_key("app", get_user, (1,), {"id": 42})
        assert "app:" in key
        assert "get_user" in key

    def test_key_template(self):
        """Should use key template when provided."""

        def get_user(id: int):
            pass

        key = generate_cache_key("app", get_user, (), {"id": 42}, "user:{id}")
        assert key == "app:user:42"

    def test_key_template_missing_arg(self):
        """Should fall back to auto-generation if template arg missing."""

        def get_user(id: int):
            pass

        key = generate_cache_key("app", get_user, (), {"foo": "bar"}, "user:{id}")
        # Should fall back to auto-generated key
        assert "app:" in key

    def test_deterministic_keys(self):
        """Same inputs should generate same keys."""

        def my_func(a: int, b: str):
            pass

        key1 = generate_cache_key("app", my_func, (), {"a": 1, "b": "test"})
        key2 = generate_cache_key("app", my_func, (), {"a": 1, "b": "test"})
        assert key1 == key2

    def test_different_args_different_keys(self):
        """Different args should generate different keys."""

        def my_func(a: int):
            pass

        key1 = generate_cache_key("app", my_func, (), {"a": 1})
        key2 = generate_cache_key("app", my_func, (), {"a": 2})
        assert key1 != key2

    def test_long_key_hashing(self):
        """Very long keys should be hashed."""

        def my_func(**kwargs):
            pass

        # Create very long kwargs
        long_kwargs = {f"key_{i}": f"value_{i}" * 50 for i in range(20)}
        key = generate_cache_key("app", my_func, (), long_kwargs)

        # Key should be truncated/hashed
        assert len(key) < 300


class TestCachedDecorator:
    """Tests for the @cached decorator."""

    def setup_method(self):
        """Set up fresh cache before each test."""
        self.cache = InMemoryCache()
        self.plugin = Cache(backend=self.cache)

    def teardown_method(self):
        """Reset plugin after each test."""
        self.plugin.reset()

    def test_caches_result(self):
        """Should cache function result."""
        call_count = 0

        @cached(ttl=60, cache=self.plugin)
        def expensive_func():
            nonlocal call_count
            call_count += 1
            return "result"

        # First call - should execute function
        result1 = expensive_func()
        assert result1 == "result"
        assert call_count == 1

        # Second call - should return cached value
        result2 = expensive_func()
        assert result2 == "result"
        assert call_count == 1  # Still 1, didn't call again

    def test_respects_ttl(self):
        """Should expire cache after TTL."""
        call_count = 0

        @cached(ttl=0.1, cache=self.plugin)  # 100ms TTL
        def func():
            nonlocal call_count
            call_count += 1
            return "result"

        func()
        assert call_count == 1

        time.sleep(0.15)  # Wait for expiration

        func()
        assert call_count == 2  # Called again after expiration

    def test_different_args_different_cache(self):
        """Different arguments should use different cache keys."""
        call_count = 0

        @cached(ttl=60, cache=self.plugin)
        def get_item(id: int):
            nonlocal call_count
            call_count += 1
            return f"item_{id}"

        result1 = get_item(id=1)
        result2 = get_item(id=2)
        result3 = get_item(id=1)  # Should be cached

        assert result1 == "item_1"
        assert result2 == "item_2"
        assert result3 == "item_1"
        assert call_count == 2  # Called twice, third was cached

    def test_custom_key_template(self):
        """Should use custom key template."""
        call_count = 0

        @cached(ttl=60, key="user:{user_id}", cache=self.plugin)
        def get_user(user_id: int):
            nonlocal call_count
            call_count += 1
            return {"id": user_id}

        get_user(user_id=42)
        get_user(user_id=42)

        assert call_count == 1

    def test_tags_for_invalidation(self):
        """Should support tags for cache invalidation."""

        @cached(ttl=60, tags={"users"}, cache=self.plugin)
        def get_users():
            return ["user1", "user2"]

        get_users()
        assert self.cache.size() == 1

        self.cache.invalidate_tags({"users"})
        assert self.cache.size() == 0

    def test_conditional_caching(self):
        """Should conditionally cache based on result."""
        call_count = 0

        @cached(ttl=60, condition=lambda r: r is not None, cache=self.plugin)
        def maybe_get_user(id: int):
            nonlocal call_count
            call_count += 1
            if id < 0:
                return None
            return {"id": id}

        # Valid result - should be cached
        maybe_get_user(id=1)
        maybe_get_user(id=1)
        assert call_count == 1  # Second call uses cache

        # None result - should NOT be cached
        maybe_get_user(id=-1)
        maybe_get_user(id=-1)
        assert call_count == 3  # Called twice for -1 (not cached)

    def test_no_cache_when_disabled(self):
        """Should not cache when plugin is disabled."""
        self.plugin.disable()
        call_count = 0

        @cached(ttl=60, cache=self.plugin)
        def func():
            nonlocal call_count
            call_count += 1
            return "result"

        func()
        func()
        assert call_count == 2  # Called twice, no caching

        self.plugin.enable()

    def test_no_cache_when_no_backend(self):
        """Should not cache when no backend configured."""
        self.plugin = Cache(backend=None)
        call_count = 0

        @cached(ttl=60, cache=self.plugin)
        def func():
            nonlocal call_count
            call_count += 1
            return "result"

        func()
        func()
        assert call_count == 2

    def test_cache_config_metadata(self):
        """Should store cache config on decorated function."""

        @cached(ttl=120, key="custom:{id}", tags={"items"}, prefix="myapp", cache=self.plugin)
        def my_func(id: int):
            pass

        assert hasattr(my_func, "_cache_config")
        config = my_func._cache_config
        assert config["ttl"] == 120
        assert config["key"] == "custom:{id}"
        assert config["tags"] == {"items"}
        assert config["prefix"] == "myapp"


class TestCacheModelPlugin:
    """Tests for Cache model helper methods."""

    def setup_method(self):
        """Set up fresh cache before each test."""
        self.cache = InMemoryCache()
        self.plugin = Cache(backend=self.cache)

    def teardown_method(self):
        """Reset plugin after each test."""
        self.plugin.reset()

    def test_invalidate_cache_by_keys(self):
        """Should invalidate specific cache keys."""

        class MyModel(BaseModel):
            __tablename__ = "cache_plugin_model_invalidate_keys"
            id: int

        Stackemic(
            "cache-plugin-model-keys",
            stacks=[Stack(MyModel)],
            plugins=[self.plugin],
            database=testing_database_for([MyModel]),
        )

        # Add some entries
        self.cache.set("key1", CacheEntry(value="1", created_at=time.time()))
        self.cache.set("key2", CacheEntry(value="2", created_at=time.time()))
        self.cache.set("key3", CacheEntry(value="3", created_at=time.time()))

        count = MyModel.invalidate_cache(keys=["key1", "key2"])
        assert count == 2
        assert self.cache.get("key1") is None
        assert self.cache.get("key2") is None
        assert self.cache.get("key3") is not None

    def test_invalidate_cache_by_tags(self):
        """Should invalidate cache entries by tags."""

        class MyModel(BaseModel):
            __tablename__ = "cache_plugin_model_invalidate_tags"
            id: int

        Stackemic(
            "cache-plugin-model-tags",
            stacks=[Stack(MyModel)],
            plugins=[self.plugin],
            database=testing_database_for([MyModel]),
        )

        self.cache.set(
            "item:1",
            CacheEntry(value="1", created_at=time.time(), tags={"items"}),
        )
        self.cache.set(
            "item:2",
            CacheEntry(value="2", created_at=time.time(), tags={"items"}),
        )

        count = MyModel.invalidate_cache(tags={"items"})
        assert count == 2
        assert self.cache.size() == 0

    def test_clear_cache(self):
        """Should clear all cache entries."""

        class MyModel(BaseModel):
            __tablename__ = "cache_plugin_model_clear"
            id: int

        Stackemic(
            "cache-plugin-model-clear",
            stacks=[Stack(MyModel)],
            plugins=[self.plugin],
            database=testing_database_for([MyModel]),
        )

        for i in range(5):
            self.cache.set(f"key{i}", CacheEntry(value=i, created_at=time.time()))

        MyModel.clear_cache()
        assert self.cache.size() == 0

    def test_get_cache_stats(self):
        """Should return cache statistics."""

        class MyModel(BaseModel):
            __tablename__ = "cache_plugin_model_stats"
            id: int

        Stackemic(
            "cache-plugin-model-stats",
            stacks=[Stack(MyModel)],
            plugins=[self.plugin],
            database=testing_database_for([MyModel]),
        )

        self.cache.set("key1", CacheEntry(value="1", created_at=time.time()))
        self.cache.set("key2", CacheEntry(value="2", created_at=time.time()))

        stats = MyModel.get_cache_stats()
        assert stats["enabled"] is True
        assert stats["backend"] == "InMemoryCache"
        assert stats["size"] == 2
        assert set(stats["keys"]) == {"key1", "key2"}

    def test_get_cache_stats_disabled(self):
        """Should indicate disabled when no backend."""
        self.plugin = Cache(backend=None)

        class MyModel(BaseModel):
            __tablename__ = "cache_plugin_model_stats_disabled"
            id: int

        Stackemic(
            "cache-plugin-model-stats-disabled",
            stacks=[Stack(MyModel)],
            plugins=[self.plugin],
            database=testing_database_for([MyModel]),
        )

        stats = MyModel.get_cache_stats()
        assert stats["enabled"] is False

    def test_plugin_marker(self):
        """Should have _cache_plugin marker."""

        class MyModel(BaseModel):
            __tablename__ = "cache_plugin_model_marker"
            id: int

        Stackemic(
            "cache-plugin-model-marker",
            stacks=[Stack(MyModel)],
            plugins=[self.plugin],
            database=testing_database_for([MyModel]),
        )

        assert hasattr(MyModel, "_cache_plugin")
        assert MyModel._cache_plugin is True


class TestCache:
    """Tests for Cache instance configuration."""

    def test_instance_configuration(self):
        cache = InMemoryCache()
        plugin = Cache(backend=cache)

        assert plugin.get_backend() is cache
        assert plugin.is_enabled() is True

    def test_instance_disabled(self):
        cache = InMemoryCache()
        plugin = Cache(backend=cache, enabled=False)

        assert plugin.get_backend() is None
        assert plugin.is_enabled() is False

    def test_instance_disable_and_enable(self):
        cache = InMemoryCache()
        plugin = Cache(backend=cache)

        plugin.disable()
        assert plugin.is_enabled() is False
        assert plugin.get_backend() is None

        plugin.enable()
        assert plugin.is_enabled() is True
        assert plugin.get_backend() is cache

    def test_instance_reset(self):
        cache = InMemoryCache()
        plugin = Cache(backend=cache)
        plugin.disable()

        plugin.reset()
        assert plugin.get_backend() is None
        assert plugin.enabled is True

    def test_no_removed_class_level_cache_configuration_api(self):
        assert not hasattr(Cache, "configure")
        with pytest.raises(TypeError):
            Cache.get_backend()  # type: ignore[misc]
        with pytest.raises(TypeError):
            Cache.is_enabled()  # type: ignore[misc]
        with pytest.raises(TypeError):
            Cache.disable()  # type: ignore[misc]
        with pytest.raises(TypeError):
            Cache.enable()  # type: ignore[misc]
        with pytest.raises(TypeError):
            Cache.reset()  # type: ignore[misc]

    def test_cached_decorator_uses_explicit_cache_instance(self):
        cache_a = InMemoryCache()
        cache_b = InMemoryCache()
        plugin_a = Cache(backend=cache_a)
        plugin_b = Cache(backend=cache_b)

        calls = 0

        @cached(ttl=60, cache=plugin_a)
        def expensive(value: int) -> int:
            nonlocal calls
            calls += 1
            return value * 2

        assert expensive(3) == 6
        assert expensive(3) == 6
        assert calls == 1
        assert cache_a.size() == 1
        assert cache_b.size() == 0

        plugin_a.disable()
        assert expensive(3) == 6
        assert calls == 2
        assert plugin_b.is_enabled() is True

    def test_cached_decorator_without_cache_instance_is_passthrough(self):
        calls = 0

        @cached(ttl=60)
        def expensive() -> str:
            nonlocal calls
            calls += 1
            return "value"

        assert expensive() == "value"
        assert expensive() == "value"
        assert calls == 2


class TestCacheBackendProtocol:
    """Tests for custom cache backend implementations."""

    def test_protocol_conformance(self):
        """InMemoryCache should conform to CacheBackend protocol."""
        cache = InMemoryCache()
        assert isinstance(cache, CacheBackend)

    def test_custom_backend(self):
        """Custom backends should work with Cache."""

        class CustomCache:
            def __init__(self):
                self._data: Dict[str, CacheEntry] = {}

            def get(self, key: str):
                return self._data.get(key)

            def set(self, key: str, entry: CacheEntry):
                self._data[key] = entry

            def delete(self, key: str) -> bool:
                if key in self._data:
                    del self._data[key]
                    return True
                return False

            def clear(self):
                self._data.clear()

            def invalidate_tags(self, tags):
                return 0

        custom = CustomCache()
        self.plugin = Cache(backend=custom)

        @cached(ttl=60, cache=self.plugin)
        def func():
            return "result"

        func()
        assert "result" in str(custom._data)

        self.plugin.reset()
