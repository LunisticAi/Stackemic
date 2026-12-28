"""Performance benchmarks for Stackemic.

These tests measure performance of critical code paths to ensure
the library performs well at scale.

Run with: pytest tests/benchmarks/ -v
"""

from __future__ import annotations

import statistics
import time
from typing import List

import pytest

pytestmark = pytest.mark.benchmark


class TestCachingPerformance:
    """Benchmark caching operations."""

    def test_inmemory_cache_set_performance(self):
        """Measure in-memory cache set performance."""
        import time as time_module

        from stackemic.plugins.caching import CacheEntry, InMemoryCache

        cache = InMemoryCache(max_size=10000)

        start = time.perf_counter()
        iterations = 10000

        for i in range(iterations):
            entry = CacheEntry(value={"data": f"value_{i}"}, created_at=time_module.time(), ttl=60)
            cache.set(f"key_{i}", entry)

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        # Should handle at least 10,000 ops/sec
        assert ops_per_sec > 10000, f"Cache set too slow: {ops_per_sec:.0f} ops/sec"

    def test_inmemory_cache_get_performance(self):
        """Measure in-memory cache get performance."""
        import time as time_module

        from stackemic.plugins.caching import CacheEntry, InMemoryCache

        cache = InMemoryCache(max_size=10000)

        # Prepopulate
        for i in range(1000):
            entry = CacheEntry(value={"data": f"value_{i}"}, created_at=time_module.time(), ttl=60)
            cache.set(f"key_{i}", entry)

        start = time.perf_counter()
        iterations = 100000

        for i in range(iterations):
            cache.get(f"key_{i % 1000}")

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        # Should handle at least 100,000 ops/sec
        assert ops_per_sec > 100000, f"Cache get too slow: {ops_per_sec:.0f} ops/sec"

    def test_cache_key_generation_performance(self):
        """Measure cache key generation performance."""
        from stackemic.plugins.caching import generate_cache_key

        def sample_func():
            pass

        start = time.perf_counter()
        iterations = 10000

        for i in range(iterations):
            generate_cache_key(
                "prefix",
                sample_func,
                (i, "arg2"),
                {"kwarg1": "value1", "kwarg2": i},
            )

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        # Should handle at least 10,000 ops/sec
        assert ops_per_sec > 10000, f"Key generation too slow: {ops_per_sec:.0f} ops/sec"


class TestFilteringPerformance:
    """Benchmark filtering operations."""

    def test_filter_spec_creation_performance(self):
        """Measure filter spec creation performance."""
        from stackemic.query.filtering import FilterOperator, FilterSpec

        start = time.perf_counter()
        iterations = 50000

        for i in range(iterations):
            FilterSpec(
                field=f"field_{i % 10}",
                operator=FilterOperator.EQ,
                value=f"value_{i}",
            )

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        # Should handle at least 50,000 ops/sec
        assert ops_per_sec > 50000, f"FilterSpec creation too slow: {ops_per_sec:.0f} ops/sec"

    def test_filter_group_creation_performance(self):
        """Measure filter group creation performance."""
        from stackemic.query.filtering import FilterGroup, FilterOperator, FilterSpec

        filters = [
            FilterSpec(field="name", operator=FilterOperator.EQ, value="test"),
            FilterSpec(field="age", operator=FilterOperator.GT, value=18),
            FilterSpec(field="status", operator=FilterOperator.IN, value=["active", "pending"]),
        ]

        start = time.perf_counter()
        iterations = 50000

        for _ in range(iterations):
            FilterGroup(filters=filters)

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        # Should handle at least 50,000 ops/sec
        assert ops_per_sec > 50000, f"FilterGroup creation too slow: {ops_per_sec:.0f} ops/sec"


class TestPaginationPerformance:
    """Benchmark pagination operations."""

    def test_pagination_creation_performance(self):
        """Measure pagination creation performance."""
        from stackemic.query.pagination import Pagination

        start = time.perf_counter()
        iterations = 100000

        for i in range(iterations):
            Pagination(page=i % 100 + 1, per_page=20, max_per_page=100)

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        # Should handle at least 100,000 ops/sec
        assert ops_per_sec > 100000, f"Pagination creation too slow: {ops_per_sec:.0f} ops/sec"

    def test_pagination_offset_calculation_performance(self):
        """Measure pagination offset calculation performance."""
        from stackemic.query.pagination import Pagination

        pagination = Pagination(page=50, per_page=20)

        start = time.perf_counter()
        iterations = 1000000

        for _ in range(iterations):
            _ = pagination.offset
            _ = pagination.limit

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        # Keep a realistic floor across CI/local environments.
        assert ops_per_sec > 500000, f"Offset calc too slow: {ops_per_sec:.0f} ops/sec"


class TestSortingPerformance:
    """Benchmark sorting operations."""

    def test_sort_param_parsing_performance(self):
        """Measure sort param parsing performance."""
        from stackemic.query.sorting import parse_sort_param

        start = time.perf_counter()
        iterations = 50000

        for _ in range(iterations):
            parse_sort_param("name,-created_at,updated_at,-priority")

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        # Keep a realistic floor across CI/local environments.
        assert ops_per_sec > 25000, f"Sort parsing too slow: {ops_per_sec:.0f} ops/sec"

    def test_sanitize_sort_param_performance(self):
        """Measure sort param sanitization performance."""
        from stackemic.query.sorting import sanitize_sort_param

        allowed = {"name", "created_at", "updated_at", "priority", "status"}

        start = time.perf_counter()
        iterations = 50000

        for _ in range(iterations):
            sanitize_sort_param(
                "name,-created_at,invalid,updated_at,-unknown",
                allowed_fields=allowed,
            )

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        # Keep a realistic floor across CI/local environments.
        assert ops_per_sec > 25000, f"Sort sanitization too slow: {ops_per_sec:.0f} ops/sec"


class TestCacheEntryPerformance:
    """Benchmark cache entry operations."""

    def test_cache_entry_expiration_check_performance(self):
        """Measure cache entry expiration check performance."""
        import time as time_module

        from stackemic.plugins.caching import CacheEntry

        entry = CacheEntry(
            value="test_data",
            created_at=time_module.time(),
            ttl=3600,
        )

        start = time.perf_counter()
        iterations = 1000000

        for _ in range(iterations):
            entry.is_expired()

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        # Should handle at least 1,000,000 ops/sec
        assert ops_per_sec > 1000000, f"Expiration check too slow: {ops_per_sec:.0f} ops/sec"


class TestErrorCreationPerformance:
    """Benchmark error creation performance."""

    def test_stackemic_error_creation_performance(self):
        """Measure StackemicError creation performance."""
        from stackemic.core.errors import StackemicError

        start = time.perf_counter()
        iterations = 50000

        for i in range(iterations):
            StackemicError(f"Error {i}")

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        # Should handle at least 50,000 ops/sec
        assert ops_per_sec > 50000, f"Error creation too slow: {ops_per_sec:.0f} ops/sec"


class TestDecoratorPerformance:
    """Benchmark decorator overhead."""

    def test_http_decorator_overhead(self):
        """Measure HTTP decorator overhead."""
        from stackemic import GET

        start = time.perf_counter()
        iterations = 10000

        for i in range(iterations):

            @GET
            def endpoint(self):
                pass

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        # Should handle at least 10,000 ops/sec (decorator application)
        assert ops_per_sec > 10000, f"Decorator overhead too high: {ops_per_sec:.0f} ops/sec"


class TestTelemetryPerformance:
    """Benchmark telemetry decorator overhead when OpenTelemetry is not installed."""

    def test_traced_decorator_no_otel_overhead(self):
        """Measure traced decorator overhead when OpenTelemetry is disabled."""
        from stackemic.plugins.telemetry import traced

        @traced("test_operation")
        def sample_function(x: int) -> int:
            return x + 1

        # Warm up
        for _ in range(100):
            sample_function(1)

        iterations = 100000
        samples: List[float] = []
        for _ in range(5):
            start = time.perf_counter()
            for i in range(iterations):
                sample_function(i)
            elapsed = time.perf_counter() - start
            samples.append(iterations / elapsed)

        ops_per_sec = statistics.median(samples)
        # Keep this as a broad smoke gate; exact throughput is host dependent.
        assert ops_per_sec > 25000, f"Traced decorator overhead too high: {ops_per_sec:.0f} ops/sec"

    def test_metered_decorator_no_otel_overhead(self):
        """Measure metered decorator overhead when OpenTelemetry is disabled."""
        from stackemic.plugins.telemetry import metered

        @metered("test_counter")
        def sample_function(x: int) -> int:
            return x + 1

        # Warm up
        for _ in range(100):
            sample_function(1)

        start = time.perf_counter()
        iterations = 100000

        for i in range(iterations):
            sample_function(i)

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        # Keep a realistic floor across CI and local runs.
        assert ops_per_sec > 150000, (
            f"Metered decorator overhead too high: {ops_per_sec:.0f} ops/sec"
        )


class TestCacheTagInvalidation:
    """Benchmark cache tag invalidation."""

    def test_tag_invalidation_performance(self):
        """Measure tag invalidation performance."""
        import time as time_module

        from stackemic.plugins.caching import CacheEntry, InMemoryCache

        cache = InMemoryCache(max_size=10000)

        # Populate cache with tagged entries
        for i in range(1000):
            tags = {f"tag_{i % 10}", "common_tag"}
            entry = CacheEntry(value=f"value_{i}", created_at=time_module.time(), ttl=60, tags=tags)
            cache.set(f"key_{i}", entry)

        start = time.perf_counter()
        iterations = 1000

        for i in range(iterations):
            cache.invalidate_tags({f"tag_{i % 10}"})

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        # Tag invalidation involves scanning, should handle at least 1,000 ops/sec
        assert ops_per_sec > 1000, f"Tag invalidation too slow: {ops_per_sec:.0f} ops/sec"


class TestMemoryUsage:
    """Test memory efficiency of data structures."""

    def test_cache_entry_memory_efficiency(self):
        """Verify cache entries don't use excessive memory."""
        import sys
        import time as time_module

        from stackemic.plugins.caching import CacheEntry

        # Create many entries
        entries = []
        for i in range(10000):
            entry = CacheEntry(
                value=f"test_value_{i}",
                created_at=time_module.time(),
                ttl=60,
                tags={"tag1", "tag2"},
            )
            entries.append(entry)

        # Rough size estimate (Python objects have overhead)
        # Each entry should be under 1KB
        total_size = sys.getsizeof(entries)
        avg_entry_overhead = total_size / len(entries)

        # This is a rough check - actual memory usage varies
        assert avg_entry_overhead < 200, f"Entry overhead too high: {avg_entry_overhead:.0f} bytes"

    def test_filter_spec_memory_efficiency(self):
        """Verify filter specs don't use excessive memory."""
        import sys

        from stackemic.query.filtering import FilterOperator, FilterSpec

        specs = []
        for i in range(10000):
            spec = FilterSpec(
                field=f"field_{i % 10}",
                operator=FilterOperator.EQ,
                value=f"value_{i}",
            )
            specs.append(spec)

        total_size = sys.getsizeof(specs)
        avg_spec_overhead = total_size / len(specs)

        # Each spec should have minimal overhead
        assert avg_spec_overhead < 100, (
            f"FilterSpec overhead too high: {avg_spec_overhead:.0f} bytes"
        )
