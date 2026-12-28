"""Exact nearest-neighbour search over vectors that are read in blocks.

A float32 matrix product gives an approximate distance for every row, and a limit for its
rounding error. Only the rows that the error limit cannot exclude are computed again in float64.
The result is the same as a float64 scan of every row, for the cost of a float32 scan.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections import OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, TypeAlias

import numpy as np

from .store import StoredIndex

_BLOCK_BYTES = 8 * 1024 * 1024
_MAX_BLOCK_ROWS = 4_096
# Below this share of the rows, a filtered search reads its rows one by one and not in blocks.
_SELECTIVE_SHARE = 8
# A smaller product of two norms can lose its precision to float32 underflow.
_SMALLEST_SAFE_SCALE = 1e-25

Rows: TypeAlias = "np.ndarray[Any, np.dtype[np.int64]]"
Matrix: TypeAlias = "np.ndarray[Any, np.dtype[np.float32]]"
Distances: TypeAlias = "np.ndarray[Any, np.dtype[np.float64]]"


@dataclass(frozen=True)
class Block:
    """Vectors with their row keys, in key order."""

    keys: Rows
    matrix: Matrix
    norms: Distances

    @property
    def size(self) -> int:
        return int(self.keys.nbytes + self.matrix.nbytes + self.norms.nbytes)


class SearchCache:
    """Keeps row keys and vector blocks of recent searches, below a size limit.

    An entry that the running search used is never removed for another entry of that search.
    An index larger than the cache therefore keeps a stable part in memory, and only the rest is
    read again.
    """

    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._entries: OrderedDict[tuple[Any, ...], tuple[Any, int, int]] = OrderedDict()
        self._size = 0
        self._clock = 0
        self._lock = threading.Lock()

    @property
    def size(self) -> int:
        return self._size

    def start(self) -> int:
        """Mark the start of a search."""

        with self._lock:
            self._clock += 1
            return self._clock

    def get(self, key: tuple[Any, ...]) -> Any | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            self._entries[key] = (entry[0], entry[1], self._clock)
            self._entries.move_to_end(key)
            return entry[0]

    def put(self, key: tuple[Any, ...], value: Any, size: int, *, search: int) -> None:
        with self._lock:
            self._remove(key)
            while self._entries and self._size + size > self._limit:
                oldest = next(iter(self._entries))
                if self._entries[oldest][2] >= search:
                    return
                self._remove(oldest)
            if self._size + size <= self._limit:
                self._entries[key] = (value, size, self._clock)
                self._size += size

    def discard(self, prefix: tuple[Any, ...]) -> None:
        with self._lock:
            for key in [key for key in self._entries if key[: len(prefix)] == prefix]:
                self._remove(key)

    def _remove(self, key: tuple[Any, ...]) -> None:
        entry = self._entries.pop(key, None)
        if entry is not None:
            self._size -= entry[1]


class Nearest:
    """The nearest rows of one query so far. Equal distances keep the older row first."""

    def __init__(self, vector: Matrix, limit: int) -> None:
        self.vector: Distances = vector.astype(np.float64)
        self.norm = float(np.sqrt(_dot(self.vector[None, :], self.vector)[0]))
        self.limit = limit
        self.keys: Rows = np.empty(0, dtype=np.int64)
        self.distances: Distances = np.empty(0, dtype=np.float64)

    @property
    def worst(self) -> float:
        return float(self.distances[-1]) if len(self.distances) == self.limit else np.inf

    def add(self, keys: Rows, distances: Distances) -> None:
        keys = np.concatenate((self.keys, keys))
        distances = np.concatenate((self.distances, distances))
        order = np.lexsort((keys, distances))[: self.limit]
        self.keys, self.distances = keys[order], distances[order]


class VectorReader:
    """Reads the vectors of one index inside one transaction."""

    def __init__(
        self, connection: sqlite3.Connection, index: StoredIndex, cache: SearchCache, store: str
    ) -> None:
        self._connection = connection
        self._index = index
        self._cache = cache
        self._scope = (store, index.id)
        self._search = cache.start()
        rows = max(1, min(_MAX_BLOCK_ROWS, _BLOCK_BYTES // (index.dimension * 4)))
        self.block_rows = 1 << (rows.bit_length() - 1)

    def nearest(
        self, vectors: Matrix, limit: int, condition: str, values: tuple[Any, ...]
    ) -> list[Nearest]:
        """The ``limit`` nearest rows of each query vector, among the rows of the condition."""

        found = [Nearest(vector, limit) for vector in vectors]
        for keys, matrix, norms in self._blocks(condition, values):
            _search_block(self._index.metric, vectors, found, keys, matrix, norms)
        return found

    def _blocks(
        self, condition: str, values: tuple[Any, ...]
    ) -> Iterator[tuple[Rows, Matrix, Distances]]:
        wanted = self._live_keys(condition, values)
        if len(wanted) * _SELECTIVE_SHARE < self._index.row_count:
            for start in range(0, len(wanted), self.block_rows):
                block = self._read_keys(wanted[start : start + self.block_rows])
                yield block.keys, block.matrix, block.norms
            return
        live = self._live_keys("", ()) if condition else wanted
        for low, high in _ranges(live, self.block_rows):
            keys = _between(wanted, low, high)
            if not len(keys):
                continue
            block = self._block(low, high, _between(live, low, high))
            if len(keys) == len(block.keys):
                yield block.keys, block.matrix, block.norms
            else:
                rows = np.searchsorted(block.keys, keys)
                yield keys, block.matrix[rows], block.norms[rows]

    def _live_keys(self, condition: str, values: tuple[Any, ...]) -> Rows:
        key = (*self._scope, "keys", self._index.version, condition, values)
        cached: Rows | None = self._cache.get(key)
        if cached is not None:
            return cached
        source = f"SELECT r.pk FROM {self._index.rows} r"
        rows = self._connection.execute(
            f"{source} WHERE r._to IS NULL AND {condition}"
            if condition
            else f"{source} INDEXED BY {self._index.live} WHERE r._to IS NULL",
            values,
        )
        keys: Rows = np.sort(np.fromiter((row[0] for row in rows), dtype=np.int64))
        self._cache.put(key, keys, keys.nbytes, search=self._search)
        return keys

    def _block(self, low: int, high: int, live: Rows) -> Block:
        key = (*self._scope, "block", low, high)
        cached: Block | None = self._cache.get(key)
        if cached is not None and _contains(cached.keys, live):
            return cached
        if len(live) * 2 >= high - low:
            block = self._to_block(
                self._connection.execute(
                    f"SELECT pk, vector FROM {self._index.vectors} WHERE pk >= ? AND pk < ?"
                    " ORDER BY pk",
                    (low, high),
                ).fetchall()
            )
        else:  # most keys of the range ended: read only the live ones
            block = self._read_keys(live)
        self._cache.put(key, block, block.size, search=self._search)
        return block

    def _read_keys(self, keys: Rows) -> Block:
        return self._to_block(
            self._connection.execute(
                f"SELECT pk, vector FROM {self._index.vectors}"
                " WHERE pk IN (SELECT value FROM json_each(?)) ORDER BY pk",
                (json.dumps(keys.tolist()),),
            ).fetchall()
        )

    def _to_block(self, rows: list[tuple[int, bytes]]) -> Block:
        matrix: Matrix = np.frombuffer(b"".join(row[1] for row in rows), dtype="<f4")
        matrix = matrix.reshape(len(rows), self._index.dimension)
        keys: Rows = np.fromiter((row[0] for row in rows), dtype=np.int64, count=len(rows))
        wide: Distances = matrix.astype(np.float64)
        return Block(keys, matrix, np.sqrt(_dot(wide, wide)))


def _search_block(
    metric: str,
    vectors: Matrix,
    found: list[Nearest],
    keys: Rows,
    matrix: Matrix,
    norms: Distances,
) -> None:
    precision = (matrix.shape[1] + 8) * 2.0**-23
    with np.errstate(all="ignore"):  # rows out of the float32 range are computed in float64
        products = (matrix @ vectors.T).astype(np.float64)
        for column, nearest in enumerate(found):
            distances, errors = _approximate(
                metric, products[:, column], norms, nearest.norm, precision
            )
            uncertain = ~np.isfinite(distances + errors) | (
                norms * nearest.norm < _SMALLEST_SAFE_SCALE
            )
            lowest = np.where(uncertain, -np.inf, distances - errors)
            limit = nearest.worst
            if len(keys) > nearest.limit:
                highest = np.where(uncertain, np.inf, distances + errors)
                limit = min(
                    limit, float(np.partition(highest, nearest.limit - 1)[nearest.limit - 1])
                )
            rows = np.flatnonzero(lowest <= limit)
            if len(rows):
                nearest.add(keys[rows], _exact(metric, matrix[rows], norms[rows], nearest))


def _approximate(
    metric: str, products: Distances, norms: Distances, norm: float, precision: float
) -> tuple[Distances, Distances]:
    scale = norms * norm
    if metric == "cosine":
        return 1.0 - products / scale, np.full(len(products), precision + 1e-12)
    if metric == "l2":
        squares = norms * norms + norm * norm
        return squares - 2.0 * products, 2.0 * precision * scale + 1e-12 * squares
    return 1.0 - products, precision * scale + 1e-12


def _exact(metric: str, matrix: Matrix, norms: Distances, nearest: Nearest) -> Distances:
    wide: Distances = matrix.astype(np.float64)
    if metric == "l2":
        wide -= nearest.vector
        return _dot(wide, wide)
    distances = _dot(wide, nearest.vector)
    if metric == "cosine":
        distances /= norms * nearest.norm
    np.subtract(1.0, distances, out=distances)
    return distances


def _dot(rows: Distances, vector: Distances) -> Distances:
    """A product that gives equal rows the same value, wherever they are in the block."""

    products: Distances = np.add.reduce(rows * vector, axis=1)
    return products


def _ranges(keys: Rows, limit: int) -> Iterator[tuple[int, int]]:
    """Split the keys into ranges of at most ``limit`` keys.

    The bounds are multiples of powers of two, so a write changes only the ranges near its rows.
    """

    if not len(keys):
        return
    pending = [(0, 1 << int(keys[-1]).bit_length())]
    while pending:
        low, high = pending.pop()
        count = len(_between(keys, low, high))
        if not count:
            continue
        if count <= limit or high - low == 1:
            yield low, high
            continue
        middle = (low + high) // 2
        pending += [(middle, high), (low, middle)]


def _between(keys: Rows, low: int, high: int) -> Rows:
    return keys[int(np.searchsorted(keys, low)) : int(np.searchsorted(keys, high))]


def _contains(keys: Rows, wanted: Rows) -> bool:
    if len(wanted) > len(keys):
        return False
    positions = np.searchsorted(keys, wanted)
    return bool(np.all(positions < len(keys)) and np.array_equal(keys[positions], wanted))


__all__ = ["Matrix", "Nearest", "SearchCache", "VectorReader"]
