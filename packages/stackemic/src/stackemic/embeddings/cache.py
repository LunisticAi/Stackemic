"""Embedding caches: the in-memory LRU default and a persistent SQLite cache."""

from __future__ import annotations

import sqlite3
import threading
import time
from array import array
from collections import OrderedDict
from pathlib import Path
from typing import Mapping, Protocol, Sequence, runtime_checkable

# (embedding fingerprint, role, sha256 of the text)
CacheKey = tuple[str, str, str]


@runtime_checkable
class EmbeddingCache(Protocol):
    """Vectors keyed by embedding fingerprint, role, and text hash."""

    def get_many(self, keys: Sequence[CacheKey]) -> dict[CacheKey, tuple[float, ...]]:
        """Return the cached vectors of `keys`; a missing key is absent from the result."""
        ...

    def put_many(self, items: Mapping[CacheKey, tuple[float, ...]]) -> None:
        """Store vectors."""
        ...

    def close(self) -> None:
        """Release resources. The runtime calls it when it stops."""
        ...


def _max_entries(label: str, value: object, *, allow_none: bool) -> int | None:
    if value is None and allow_none:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{label} max_entries must be an integer >= 0")
    return value


class MemoryEmbeddingCache:
    """Least-recently-used cache in process memory. `max_entries=0` disables it."""

    def __init__(self, max_entries: int = 10_000) -> None:
        self._max_entries = _max_entries("MemoryEmbeddingCache", max_entries, allow_none=False)
        self._entries: OrderedDict[CacheKey, tuple[float, ...]] = OrderedDict()
        self._lock = threading.Lock()

    @property
    def max_entries(self) -> int:
        return self._max_entries or 0

    def get_many(self, keys: Sequence[CacheKey]) -> dict[CacheKey, tuple[float, ...]]:
        if not self._max_entries:
            return {}
        found: dict[CacheKey, tuple[float, ...]] = {}
        with self._lock:
            for key in keys:
                vector = self._entries.get(key)
                if vector is not None:
                    self._entries.move_to_end(key)
                    found[key] = vector
        return found

    def put_many(self, items: Mapping[CacheKey, tuple[float, ...]]) -> None:
        if not self._max_entries:
            return
        with self._lock:
            for key, vector in items.items():
                self._entries[key] = vector
                self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def close(self) -> None:
        return None

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


class SQLiteEmbeddingCache:
    """Persistent cache in one SQLite file, kept across restarts.

    Vectors are stored as float64, so a cached vector equals the vector that was embedded.
    With `max_entries`, the least recently used vectors are removed after each write.
    """

    def __init__(self, path: str | Path, *, max_entries: int | None = None) -> None:
        self._path = Path(path)
        self._max_entries = _max_entries("SQLiteEmbeddingCache", max_entries, allow_none=True)
        self._lock = threading.Lock()
        self._connection: sqlite3.Connection | None = None

    @property
    def path(self) -> Path:
        return self._path

    def _connect(self) -> sqlite3.Connection:
        if self._connection is None:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(str(self._path), check_same_thread=False)
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS embedding_cache ("
                "fingerprint TEXT NOT NULL, role TEXT NOT NULL, text_hash TEXT NOT NULL, "
                "vector BLOB NOT NULL, used_at REAL NOT NULL, "
                "PRIMARY KEY (fingerprint, role, text_hash))"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS embedding_cache_used_at ON embedding_cache (used_at)"
            )
            connection.commit()
            self._connection = connection
        return self._connection

    def get_many(self, keys: Sequence[CacheKey]) -> dict[CacheKey, tuple[float, ...]]:
        if not keys:
            return {}
        found: dict[CacheKey, tuple[float, ...]] = {}
        with self._lock:
            connection = self._connect()
            for key in dict.fromkeys(keys):
                row = connection.execute(
                    "SELECT vector FROM embedding_cache "
                    "WHERE fingerprint = ? AND role = ? AND text_hash = ?",
                    key,
                ).fetchone()
                if row is not None:
                    found[key] = tuple(array("d", row[0]))
            if found:
                now = time.time()
                connection.executemany(
                    "UPDATE embedding_cache SET used_at = ? "
                    "WHERE fingerprint = ? AND role = ? AND text_hash = ?",
                    [(now, *key) for key in found],
                )
                connection.commit()
        return found

    def put_many(self, items: Mapping[CacheKey, tuple[float, ...]]) -> None:
        if not items or self._max_entries == 0:
            return
        now = time.time()
        with self._lock:
            connection = self._connect()
            connection.executemany(
                "INSERT OR REPLACE INTO embedding_cache "
                "(fingerprint, role, text_hash, vector, used_at) VALUES (?, ?, ?, ?, ?)",
                [(*key, array("d", vector).tobytes(), now) for key, vector in items.items()],
            )
            if self._max_entries is not None:
                connection.execute(
                    "DELETE FROM embedding_cache WHERE rowid IN ("
                    "SELECT rowid FROM embedding_cache ORDER BY used_at, rowid "
                    "LIMIT max(0, (SELECT count(*) FROM embedding_cache) - ?))",
                    (self._max_entries,),
                )
            connection.commit()

    def close(self) -> None:
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None

    def __len__(self) -> int:
        with self._lock:
            return int(
                self._connect().execute("SELECT count(*) FROM embedding_cache").fetchone()[0]
            )


__all__ = ["CacheKey", "EmbeddingCache", "MemoryEmbeddingCache", "SQLiteEmbeddingCache"]
