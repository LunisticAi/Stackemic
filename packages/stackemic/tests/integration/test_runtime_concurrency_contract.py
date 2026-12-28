from __future__ import annotations

import threading
import time

from stackemic.plugins.caching import CacheEntry, InMemoryCache


def test_concurrent_cache_reads_and_writes_preserve_consistency() -> None:
    cache = InMemoryCache(max_size=2000)
    for i in range(500):
        cache.set(f"seed_{i}", CacheEntry(value=i, created_at=time.time(), ttl=3600))

    errors: list[Exception] = []

    def _reader(thread_id: int) -> None:
        try:
            for i in range(2000):
                key = f"seed_{(thread_id * 31 + i) % 500}"
                entry = cache.get(key)
                if entry is not None:
                    _ = entry.value
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    def _writer(thread_id: int) -> None:
        try:
            for i in range(600):
                key = f"write_{thread_id}_{i}"
                cache.set(key, CacheEntry(value=f"v-{i}", created_at=time.time(), ttl=3600))
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads: list[threading.Thread] = []
    for t in range(4):
        threads.append(threading.Thread(target=_reader, args=(t,)))
    for t in range(4):
        threads.append(threading.Thread(target=_writer, args=(t,)))

    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(cache._data) <= cache._max_size  # type: ignore[attr-defined]


def test_concurrent_cache_reads_do_not_raise_under_contention() -> None:
    cache = InMemoryCache(max_size=1024)
    for i in range(256):
        cache.set(f"k_{i}", CacheEntry(value=f"v_{i}", created_at=time.time(), ttl=3600))

    errors: list[Exception] = []

    def _read_worker(offset: int) -> None:
        try:
            for i in range(3000):
                cache.get(f"k_{(i + offset) % 256}")
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    workers = [threading.Thread(target=_read_worker, args=(idx * 7,)) for idx in range(10)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()

    assert errors == []
