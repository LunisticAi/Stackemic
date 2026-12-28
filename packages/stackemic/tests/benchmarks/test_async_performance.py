"""Async and concurrent performance benchmarks.

These benchmarks test:
- Async endpoint handler performance
- Concurrent cache operations
- Thread safety under load
- Async decorator overhead
"""

from __future__ import annotations

import asyncio
import gc
import statistics
import threading
import time
import warnings
from concurrent.futures import ThreadPoolExecutor
from typing import List

import pytest

_ASYNC_BATCH_PROCESSING_BASELINE_RATIO: float = 0.35


class TestAsyncDecoratorPerformance:
    """Benchmark async decorator overhead."""

    @pytest.mark.asyncio
    async def test_traced_async_decorator_overhead(self):
        """Measure traced decorator overhead on async functions."""
        from stackemic.plugins.telemetry import traced

        @traced("test_operation")
        async def sample_async_function(x: int) -> int:
            return x + 1

        # Warm up
        for _ in range(100):
            await sample_async_function(1)

        start = time.perf_counter()
        iterations = 10000

        for i in range(iterations):
            await sample_async_function(i)

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        # Keep this as a broad smoke gate; exact throughput is host dependent.
        assert ops_per_sec > 25000, f"Async traced overhead too high: {ops_per_sec:.0f} ops/sec"

    @pytest.mark.asyncio
    async def test_timed_async_decorator_overhead(self):
        """Measure timed decorator overhead on async functions."""
        from stackemic.plugins.telemetry import timed

        @timed("test_timer")
        async def sample_async_function(x: int) -> int:
            return x + 1

        # Warm up
        for _ in range(100):
            await sample_async_function(1)

        start = time.perf_counter()
        iterations = 10000

        for i in range(iterations):
            await sample_async_function(i)

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        assert ops_per_sec > 50000, f"Async timed overhead too high: {ops_per_sec:.0f} ops/sec"


class TestConcurrentCacheAccess:
    """Benchmark concurrent cache access patterns."""

    def test_concurrent_cache_reads(self):
        """Measure cache performance under concurrent reads."""
        import time as time_module

        from stackemic.plugins.caching import CacheEntry, InMemoryCache

        cache = InMemoryCache(max_size=10000)

        # Prepopulate cache
        for i in range(1000):
            entry = CacheEntry(value=f"value_{i}", created_at=time_module.time(), ttl=3600)
            cache.set(f"key_{i}", entry)

        read_count = [0]
        errors = []

        def reader_thread(thread_id: int, iterations: int):
            try:
                for i in range(iterations):
                    key = f"key_{(thread_id * 100 + i) % 1000}"
                    result = cache.get(key)
                    if result is not None:
                        read_count[0] += 1
            except Exception as e:
                errors.append(e)

        start = time.perf_counter()
        threads = []
        iterations_per_thread = 5000

        # Spawn 10 reader threads
        for t in range(10):
            thread = threading.Thread(target=reader_thread, args=(t, iterations_per_thread))
            threads.append(thread)
            thread.start()

        for thread in threads:
            thread.join()

        elapsed = time.perf_counter() - start
        total_reads = iterations_per_thread * 10
        ops_per_sec = total_reads / elapsed

        assert not errors, f"Errors during concurrent reads: {errors}"
        # Concurrent reads should still be fast
        assert ops_per_sec > 50000, f"Concurrent cache reads too slow: {ops_per_sec:.0f} ops/sec"

    def test_concurrent_cache_reads_cleanup_no_resource_warning(self):
        gc.collect()
        with warnings.catch_warnings(record=True) as captured:
            warnings.simplefilter("always")
            gc.collect()

        assert not any(
            item.category is ResourceWarning and "unclosed" in str(item.message).lower()
            for item in captured
        )
        assert not any(
            item.category.__name__ == "PytestUnraisableExceptionWarning"
            and "unclosed" in str(item.message).lower()
            for item in captured
        )

    def test_concurrent_cache_writes(self):
        """Measure cache performance under concurrent writes."""
        import time as time_module

        from stackemic.plugins.caching import CacheEntry, InMemoryCache

        cache = InMemoryCache(max_size=50000)
        errors = []

        def writer_thread(thread_id: int, iterations: int):
            try:
                for i in range(iterations):
                    key = f"key_{thread_id}_{i}"
                    entry = CacheEntry(value=f"value_{i}", created_at=time_module.time(), ttl=3600)
                    cache.set(key, entry)
            except Exception as e:
                errors.append(e)

        start = time.perf_counter()
        threads = []
        iterations_per_thread = 2000

        # Spawn 10 writer threads
        for t in range(10):
            thread = threading.Thread(target=writer_thread, args=(t, iterations_per_thread))
            threads.append(thread)
            thread.start()

        for thread in threads:
            thread.join()

        elapsed = time.perf_counter() - start
        total_writes = iterations_per_thread * 10
        ops_per_sec = total_writes / elapsed

        assert not errors, f"Errors during concurrent writes: {errors}"
        # Concurrent writes should be reasonably fast
        assert ops_per_sec > 10000, f"Concurrent cache writes too slow: {ops_per_sec:.0f} ops/sec"

    def test_concurrent_read_write_mix(self):
        """Measure cache performance under mixed read/write load."""
        import time as time_module

        from stackemic.plugins.caching import CacheEntry, InMemoryCache

        cache = InMemoryCache(max_size=10000)

        # Prepopulate
        for i in range(500):
            entry = CacheEntry(value=f"value_{i}", created_at=time_module.time(), ttl=3600)
            cache.set(f"key_{i}", entry)

        errors = []
        operations = [0]

        def mixed_thread(thread_id: int, iterations: int):
            try:
                for i in range(iterations):
                    if i % 5 == 0:  # 20% writes
                        key = f"key_{(thread_id * 100 + i) % 1000}"
                        entry = CacheEntry(
                            value=f"new_value_{i}", created_at=time_module.time(), ttl=3600
                        )
                        cache.set(key, entry)
                    else:  # 80% reads
                        key = f"key_{(thread_id * 100 + i) % 500}"
                        _ = cache.get(key)
                    operations[0] += 1
            except Exception as e:
                errors.append(e)

        start = time.perf_counter()
        threads = []
        iterations_per_thread = 5000

        for t in range(10):
            thread = threading.Thread(target=mixed_thread, args=(t, iterations_per_thread))
            threads.append(thread)
            thread.start()

        for thread in threads:
            thread.join()

        elapsed = time.perf_counter() - start
        total_ops = iterations_per_thread * 10
        ops_per_sec = total_ops / elapsed

        assert not errors, f"Errors during mixed operations: {errors}"
        assert ops_per_sec > 30000, f"Mixed cache operations too slow: {ops_per_sec:.0f} ops/sec"


class TestAsyncConcurrentExecution:
    """Benchmark async concurrent execution patterns."""

    @pytest.mark.asyncio
    async def test_concurrent_async_tasks(self):
        """Measure performance of concurrent async tasks."""
        from stackemic.plugins.telemetry import traced

        @traced("concurrent_task")
        async def sample_task(task_id: int) -> int:
            # Simulate some async work
            await asyncio.sleep(0.0001)  # 0.1ms
            return task_id

        start = time.perf_counter()

        # Run 100 concurrent tasks
        tasks = [sample_task(i) for i in range(100)]
        results = await asyncio.gather(*tasks)

        elapsed = time.perf_counter() - start

        assert len(results) == 100
        # 100 tasks with 0.1ms each should complete in < 0.5s with concurrency
        assert elapsed < 0.5, f"Concurrent tasks too slow: {elapsed:.2f}s"

    @pytest.mark.asyncio
    async def test_async_batch_processing(self):
        """Measure performance of async batch processing."""
        from stackemic.plugins.telemetry import traced

        @traced("batch_item")
        async def process_item(item: int) -> int:
            return item * 2

        async def process_item_plain(item: int) -> int:
            return item * 2

        async def measure(fn) -> float:
            async def process_batch(batch: List[int]) -> List[int]:
                tasks = [fn(item) for item in batch]
                return await asyncio.gather(*tasks)

            # Warm-up to stabilize first-iteration event-loop / tracer overhead.
            warmup_batch = list(range(100))
            for _ in range(10):
                await process_batch(warmup_batch)

            samples: List[float] = []
            repetitions = 7
            for _ in range(repetitions):
                start = time.perf_counter()
                total_items = 0

                # Process 10 batches of 100 items each.
                for batch_num in range(10):
                    batch = list(range(batch_num * 100, (batch_num + 1) * 100))
                    results = await process_batch(batch)
                    total_items += len(results)

                elapsed = time.perf_counter() - start
                samples.append(total_items / elapsed)

            assert len(samples) == repetitions
            return statistics.median(samples)

        plain_items_per_sec = await measure(process_item_plain)
        traced_items_per_sec = await measure(process_item)

        min_ratio_items_per_sec = plain_items_per_sec * _ASYNC_BATCH_PROCESSING_BASELINE_RATIO
        min_items_per_sec = max(25_000.0, min_ratio_items_per_sec)

        assert traced_items_per_sec >= min_ratio_items_per_sec, (
            "Batch processing overhead too high: traced "
            f"{traced_items_per_sec:.0f} items/sec vs plain "
            f"{plain_items_per_sec:.0f} items/sec "
            f"(minimum {min_ratio_items_per_sec:.0f})"
        )
        assert traced_items_per_sec >= min_items_per_sec, (
            f"Batch processing too slow: {traced_items_per_sec:.0f} items/sec "
            f"(minimum {min_items_per_sec:.0f})"
        )


class TestThreadPoolPerformance:
    """Benchmark thread pool operations."""

    def test_thread_pool_query_execution(self):
        """Measure performance of thread pool for CPU-bound work."""
        from stackemic.plugins.caching import generate_cache_key

        def cpu_work(i: int) -> str:
            def dummy():
                pass

            # Generate cache key (involves hashing)
            return generate_cache_key("prefix", dummy, (i,), {"data": f"value_{i}"})

        start = time.perf_counter()
        iterations = 1000

        with ThreadPoolExecutor(max_workers=4) as executor:
            futures = [executor.submit(cpu_work, i) for i in range(iterations)]
            results = [f.result() for f in futures]

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        assert len(results) == iterations
        # Thread pool should speed up CPU-bound work
        assert ops_per_sec > 5000, f"Thread pool too slow: {ops_per_sec:.0f} ops/sec"


class TestCachingPluginThreadSafety:
    """Test thread safety of the caching plugin."""

    def test_cached_decorator_thread_safety(self):
        """Verify @cached decorator is thread-safe."""
        from stackemic.plugins.caching import Cache, InMemoryCache, cached

        cache = InMemoryCache(max_size=1000)
        plugin = Cache(backend=cache)

        call_count = [0]
        lock = threading.Lock()

        @cached(ttl=60, cache=plugin)
        def expensive_computation(x: int) -> int:
            with lock:
                call_count[0] += 1
            return x * 2

        errors = []
        results = []

        def caller_thread(iterations: int):
            try:
                for i in range(iterations):
                    # Same args should hit cache after first call
                    result = expensive_computation(i % 10)
                    results.append(result)
            except Exception as e:
                errors.append(e)

        threads = []
        for _ in range(10):
            thread = threading.Thread(target=caller_thread, args=(100,))
            threads.append(thread)
            thread.start()

        for thread in threads:
            thread.join()

        assert not errors, f"Errors during thread-safe caching: {errors}"
        assert len(results) == 1000  # 10 threads * 100 iterations

        # With caching, should have far fewer actual computations than calls
        # Each unique key (0-9) should only compute once or a few times
        assert call_count[0] <= 100, f"Too many computations: {call_count[0]}, caching not working"


class TestHighConcurrencyLoad:
    """Test behavior under high concurrency load."""

    def test_cache_under_high_thread_count(self):
        """Test cache with many concurrent threads."""
        import time as time_module

        from stackemic.plugins.caching import CacheEntry, InMemoryCache

        cache = InMemoryCache(max_size=10000)

        # Prepopulate
        for i in range(1000):
            entry = CacheEntry(value=f"value_{i}", created_at=time_module.time(), ttl=3600)
            cache.set(f"key_{i}", entry)

        errors = []
        total_ops = [0]

        def worker(thread_id: int, iterations: int):
            try:
                for i in range(iterations):
                    if i % 10 == 0:
                        entry = CacheEntry(
                            value=f"new_{i}", created_at=time_module.time(), ttl=3600
                        )
                        cache.set(f"key_{thread_id}_{i}", entry)
                    else:
                        _ = cache.get(f"key_{i % 1000}")
                    total_ops[0] += 1
            except Exception as e:
                errors.append(e)

        start = time.perf_counter()
        threads = []

        # 50 concurrent threads
        for t in range(50):
            thread = threading.Thread(target=worker, args=(t, 500))
            threads.append(thread)
            thread.start()

        for thread in threads:
            thread.join()

        elapsed = time.perf_counter() - start
        ops_per_sec = (50 * 500) / elapsed

        assert not errors, f"Errors under high load: {errors}"
        # Should handle high concurrency (slightly lower threshold due to thread contention)
        assert ops_per_sec > 40000, (
            f"Performance under high load too slow: {ops_per_sec:.0f} ops/sec"
        )
