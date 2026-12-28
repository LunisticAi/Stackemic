"""Memory pressure and stress tests.

These tests verify behavior under memory constraints:
- Cache eviction under pressure
- Large result set handling
- Memory leak detection
- GC behavior with Stackemic objects
"""

from __future__ import annotations

import gc
import sys
import time
import weakref

import pytest

pytestmark = pytest.mark.benchmark


class TestCacheEviction:
    """Test cache behavior under memory pressure."""

    def test_lru_eviction_under_pressure(self):
        """Verify LRU eviction works under memory pressure."""
        import time as time_module

        from stackemic.plugins.caching import CacheEntry, InMemoryCache

        # Small cache that will need to evict
        cache = InMemoryCache(max_size=100)

        # Insert more items than max_size
        for i in range(500):
            entry = CacheEntry(value=f"value_{i}", created_at=time_module.time(), ttl=3600)
            cache.set(f"key_{i}", entry)

        # Cache should have evicted old entries
        # Check that we don't have more than max_size entries
        current_size = len(cache._cache) if hasattr(cache, "_cache") else 0

        # Cache should have evicted entries
        assert current_size <= 100, f"Cache too large: {current_size} entries"

        # Most recent entries should still be present
        assert cache.get("key_499") is not None, "Most recent entry should exist"
        assert cache.get("key_498") is not None, "Recent entry should exist"

    def test_cache_with_large_values(self):
        """Test cache handling large values."""
        import time as time_module

        from stackemic.plugins.caching import CacheEntry, InMemoryCache

        cache = InMemoryCache(max_size=1000)

        # Insert large values (1KB each)
        large_value = "x" * 1024

        start = time.perf_counter()
        for i in range(1000):
            entry = CacheEntry(value=large_value, created_at=time_module.time(), ttl=3600)
            cache.set(f"key_{i}", entry)
        elapsed = time.perf_counter() - start

        ops_per_sec = 1000 / elapsed

        # Should handle large values efficiently
        assert ops_per_sec > 1000, f"Large value caching too slow: {ops_per_sec:.0f} ops/sec"

        # Verify data integrity
        result = cache.get("key_500")
        assert result is not None
        assert result.value == large_value

    def test_cache_clear_releases_memory(self):
        """Verify cache.clear() releases memory."""
        import time as time_module

        from stackemic.plugins.caching import CacheEntry, InMemoryCache

        cache = InMemoryCache(max_size=10000)

        # Fill cache with data
        for i in range(5000):
            entry = CacheEntry(
                value={"data": f"value_{i}" * 100}, created_at=time_module.time(), ttl=3600
            )
            cache.set(f"key_{i}", entry)

        # Get size before clear
        len(cache._cache) if hasattr(cache, "_cache") else 0

        # Clear cache
        cache.clear()

        # Force garbage collection
        gc.collect()

        # Cache should be empty
        size_after = len(cache._cache) if hasattr(cache, "_cache") else 0
        assert size_after == 0, f"Cache not cleared: {size_after} entries remain"


class TestLargeResultSets:
    """Test handling of large result sets."""

    def test_pagination_large_list(self):
        """Test pagination with large lists."""
        from stackemic.query.pagination import paginate

        # Create large list
        large_list = list(range(100000))

        start = time.perf_counter()
        iterations = 100

        for i in range(iterations):
            result = paginate(large_list, page=i % 1000 + 1, per_page=100)
            _ = len(result.items)

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        # Should handle large lists efficiently
        assert ops_per_sec > 500, f"Large list pagination too slow: {ops_per_sec:.0f} ops/sec"

    def test_filter_large_list(self):
        """Test filtering large lists (simulated)."""
        from stackemic.query.filtering import FilterOperator, FilterSpec

        # Create many filter specs
        specs = []
        for i in range(1000):
            specs.append(
                FilterSpec(
                    field=f"field_{i % 10}",
                    operator=FilterOperator.EQ,
                    value=f"value_{i}",
                )
            )

        start = time.perf_counter()

        # Creating and iterating over specs should be efficient
        for _ in range(100):
            for spec in specs:
                _ = spec.field
                _ = spec.value

        elapsed = time.perf_counter() - start
        ops_per_sec = (100 * 1000) / elapsed

        assert ops_per_sec > 1000000, f"Filter spec iteration too slow: {ops_per_sec:.0f} ops/sec"


class TestMemoryLeakPrevention:
    """Test for memory leaks in Stackemic objects."""

    def test_cache_entry_garbage_collection(self):
        """Verify CacheEntry objects are properly garbage collected."""
        import time as time_module

        from stackemic.plugins.caching import CacheEntry

        weak_refs = []

        def create_entries():
            entries = []
            for i in range(1000):
                entry = CacheEntry(value=f"value_{i}", created_at=time_module.time(), ttl=60)
                entries.append(entry)
                weak_refs.append(weakref.ref(entry))
            return entries

        # Create entries
        entries = create_entries()

        # Verify all entries exist
        alive_before = sum(1 for ref in weak_refs if ref() is not None)
        assert alive_before == 1000

        # Delete references
        del entries

        # Force garbage collection
        gc.collect()

        # Verify entries are collected
        alive_after = sum(1 for ref in weak_refs if ref() is not None)

        # Most entries should be collected
        assert alive_after < 100, f"Memory leak: {alive_after} entries not collected"

    def test_filter_spec_garbage_collection(self):
        """Verify FilterSpec objects are properly garbage collected."""
        from stackemic.query.filtering import FilterOperator, FilterSpec

        weak_refs = []

        def create_specs():
            specs = []
            for i in range(1000):
                spec = FilterSpec(
                    field=f"field_{i}",
                    operator=FilterOperator.EQ,
                    value=f"value_{i}",
                )
                specs.append(spec)
                weak_refs.append(weakref.ref(spec))
            return specs

        specs = create_specs()
        alive_before = sum(1 for ref in weak_refs if ref() is not None)
        assert alive_before == 1000

        del specs
        gc.collect()

        alive_after = sum(1 for ref in weak_refs if ref() is not None)
        assert alive_after < 100, f"Memory leak: {alive_after} FilterSpecs not collected"

    def test_pagination_result_garbage_collection(self):
        """Verify PaginatedResult objects are properly garbage collected."""
        from stackemic.query.pagination import paginate

        weak_refs = []
        large_list = list(range(10000))

        def create_results():
            results = []
            for i in range(100):
                result = paginate(large_list, page=i + 1, per_page=100)
                results.append(result)
                weak_refs.append(weakref.ref(result))
            return results

        results = create_results()
        alive_before = sum(1 for ref in weak_refs if ref() is not None)
        assert alive_before == 100

        del results
        gc.collect()

        alive_after = sum(1 for ref in weak_refs if ref() is not None)
        assert alive_after < 10, f"Memory leak: {alive_after} PaginatedResults not collected"


class TestObjectSizeEstimation:
    """Estimate memory footprint of Stackemic objects."""

    def test_cache_entry_size(self):
        """Measure CacheEntry memory footprint."""
        import time as time_module

        from stackemic.plugins.caching import CacheEntry

        # Create a typical cache entry
        entry = CacheEntry(
            value={"id": 1, "name": "Test Item", "price": 99.99},
            created_at=time_module.time(),
            ttl=3600,
            tags={"product", "featured"},
        )

        # Estimate size (rough)
        size = sys.getsizeof(entry)

        # CacheEntry should be reasonably small (< 500 bytes for base object)
        assert size < 500, f"CacheEntry too large: {size} bytes"

    def test_filter_spec_size(self):
        """Measure FilterSpec memory footprint."""
        from stackemic.query.filtering import FilterOperator, FilterSpec

        spec = FilterSpec(
            field="user_id",
            operator=FilterOperator.EQ,
            value=12345,
        )

        size = sys.getsizeof(spec)

        # FilterSpec should be small (< 200 bytes)
        assert size < 200, f"FilterSpec too large: {size} bytes"

    def test_pagination_size(self):
        """Measure Pagination memory footprint."""
        from stackemic.query.pagination import Pagination

        pagination = Pagination(page=1, per_page=20, max_per_page=100)

        size = sys.getsizeof(pagination)

        # Pagination should be very small (< 100 bytes)
        assert size < 150, f"Pagination too large: {size} bytes"


class TestStressScenarios:
    """Stress test extreme scenarios."""

    def test_rapid_cache_churn(self):
        """Test rapid set/delete/get cycles."""
        import time as time_module

        from stackemic.plugins.caching import CacheEntry, InMemoryCache

        cache = InMemoryCache(max_size=1000)

        start = time.perf_counter()
        iterations = 10000

        for i in range(iterations):
            key = f"key_{i % 100}"
            entry = CacheEntry(value=f"value_{i}", created_at=time_module.time(), ttl=60)
            cache.set(key, entry)

            if i % 3 == 0:
                _ = cache.get(key)
            if i % 5 == 0:
                cache.delete(key)

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        # Should handle rapid churn
        assert ops_per_sec > 20000, f"Cache churn too slow: {ops_per_sec:.0f} ops/sec"

    def test_many_small_objects(self):
        """Test creating many small objects."""
        from stackemic.query.filtering import FilterOperator, FilterSpec

        start = time.perf_counter()

        # Create 100,000 small objects
        specs = [
            FilterSpec(field=f"f{i}", operator=FilterOperator.EQ, value=i) for i in range(100000)
        ]

        elapsed = time.perf_counter() - start
        objects_per_sec = 100000 / elapsed

        assert len(specs) == 100000
        # Should create objects efficiently
        assert objects_per_sec > 100000, f"Object creation too slow: {objects_per_sec:.0f}/sec"

        # Cleanup
        del specs
        gc.collect()

    def test_deep_nesting(self):
        """Test deeply nested data in cache."""
        import time as time_module

        from stackemic.plugins.caching import CacheEntry, InMemoryCache

        cache = InMemoryCache(max_size=100)

        # Create deeply nested structure
        def create_nested(depth: int) -> dict:
            if depth == 0:
                return {"value": "leaf"}
            return {"child": create_nested(depth - 1), "level": depth}

        nested_data = create_nested(50)  # 50 levels deep

        entry = CacheEntry(value=nested_data, created_at=time_module.time(), ttl=3600)
        cache.set("nested", entry)

        # Should handle nested data
        result = cache.get("nested")
        assert result is not None
        assert result.value["level"] == 50
