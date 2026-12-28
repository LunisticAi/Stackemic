"""Vector backend that stores and searches vectors in one SQLite file."""

from __future__ import annotations

import asyncio
import json
import math
import sqlite3
import time
from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import timedelta
from itertools import islice
from pathlib import Path
from typing import Any, TypeVar

import numpy as np
from stackemic.vectors.backend import (
    VectorError,
    VectorIndexNotFoundError,
    VectorSearchModeError,
)
from stackemic.vectors.query import VectorQuery
from stackemic.vectors.results import IndexInfo, ScanPage, SearchResult, SearchResults
from stackemic.vectors.toolkit import (
    bound_index_name,
    declared_field,
    encode_scan_cursor,
    relevance_score,
    require_one_batch,
    require_page_size,
    resume_scan,
    scan_signature,
    semantic_score,
    validate_vector,
    vector_column_for,
)

from . import text
from .filters import compile_filters
from .search import Matrix, SearchCache, VectorReader
from .store import SecondaryIndex, Store, StoredIndex, load_index

_R = TypeVar("_R")
_COLUMN_TYPES = {
    "str": "TEXT",
    "int": "INTEGER",
    "float": "REAL",
    "bool": "INTEGER",
    "list": "TEXT",
}
_DEFAULT_LIMIT = 10
_WRITE_ROWS = 1_000
_BOUND_IDS = 500
_PURGE_ROWS = 10_000

Row = dict[str, Any]


class SQLiteVectorBackend:
    """Exact vector search, BM25 full-text search and stable scans in one SQLite file.

    Every method runs its SQLite and ``numpy`` work in a worker thread. Reads see one version of
    the file and never wait for a writer. A write is one transaction.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        cache_bytes: int = 256 * 1024 * 1024,
        snapshot_retention: timedelta = timedelta(hours=1),
    ) -> None:
        self._store = Store(Path(path))
        self._cache = SearchCache(cache_bytes)
        self._retention = snapshot_retention

    @property
    def path(self) -> Path:
        return self._store.path

    def close(self) -> None:
        """Close the idle connections. The next call opens the file again."""

        self._store.close()

    async def health(self) -> dict[str, Any]:
        """Report whether the file opens, and the names of its indexes."""

        try:
            names = [info.name for info in await self.list_indexes()]
        except (VectorError, OSError) as exc:
            return {
                "status": "error",
                "path": str(self.path),
                "connected": False,
                "index_names": [],
                "detail": str(exc),
            }
        return {
            "status": "connected",
            "path": str(self.path),
            "connected": True,
            "index_names": names,
        }

    # Index lifecycle

    async def create_index(
        self, name: str, dimension: int, metric: str = "cosine", **config: Any
    ) -> IndexInfo:
        return await asyncio.to_thread(self._create_index, name, dimension, metric, config)

    def _create_index(
        self, name: str, dimension: int, metric: str, config: dict[str, Any]
    ) -> IndexInfo:
        if isinstance(dimension, bool) or not isinstance(dimension, int) or dimension <= 0:
            raise ValueError("Vector index dimension must be a positive integer")
        if metric not in {"cosine", "l2", "dot"}:
            raise ValueError("Vector index metric must be 'cosine', 'l2', or 'dot'")
        vector_column = str(config.pop("vector_column", "vector"))
        upsert_key = str(config.pop("upsert_key", "id") or "id")
        fields = {"id": "str", upsert_key: "str"}
        for item in config.pop("schema_fields", None) or ():
            declared = declared_field(item)
            if declared is not None and declared[0] != vector_column:
                fields.setdefault(*declared)
        with self._store.write() as connection:
            if _exists(connection, name):
                raise VectorError(f"Vector index '{name}' already exists")
            stored = {key: str(value) for key, value in config.items()}
            index_id = connection.execute(
                "INSERT INTO stackemic_vector_indexes (name, dimension, metric, vector_column,"
                " upsert_key, config, fields, version, oldest_version, row_count)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, 1, 1, 0)",
                (
                    name,
                    dimension,
                    metric,
                    vector_column,
                    upsert_key,
                    json.dumps(stored),
                    json.dumps(list(fields.items())),
                ),
            ).lastrowid
            connection.execute(
                "INSERT INTO stackemic_vector_versions VALUES (?, 1, ?)", (index_id, time.time())
            )
            index = load_index(connection, name)
            columns = ", ".join(
                f"c{position} {_COLUMN_TYPES[kind]}"
                for position, kind in enumerate(fields.values())
            )
            connection.execute(
                f"CREATE TABLE {index.rows} (pk INTEGER PRIMARY KEY AUTOINCREMENT,"
                f" _from INTEGER NOT NULL, _to INTEGER, {columns})"
            )
            connection.execute(
                f"CREATE TABLE {index.vectors} (pk INTEGER PRIMARY KEY, vector BLOB NOT NULL)"
            )
            connection.execute(
                f"CREATE UNIQUE INDEX v{index.id}_key ON {index.rows}({index.column(upsert_key)})"
                " WHERE _to IS NULL"
            )
            connection.execute(
                f"CREATE INDEX {index.live} ON {index.rows}(_from, _to) WHERE _to IS NULL"
            )
            connection.execute(
                f"CREATE INDEX v{index.id}_ended ON {index.rows}(_to) WHERE _to IS NOT NULL"
            )
        return IndexInfo(name=name, dimension=dimension, metric=metric, config=dict(config))

    async def delete_index(self, name: str) -> None:
        await asyncio.to_thread(self._delete_index, name)

    def _delete_index(self, name: str) -> None:
        with self._store.write() as connection:
            index = load_index(connection, name)
            for entry in index.full_text:
                connection.execute(f"DROP TABLE {index.physical(entry)}")
            connection.execute(f"DROP TABLE {index.rows}")
            connection.execute(f"DROP TABLE {index.vectors}")
            for table in ("versions", "secondary"):
                connection.execute(
                    f"DELETE FROM stackemic_vector_{table} WHERE index_id = ?", (index.id,)
                )
            connection.execute("DELETE FROM stackemic_vector_indexes WHERE id = ?", (index.id,))
        self._cache.discard((self._store.identity, index.id))

    async def list_indexes(self) -> list[IndexInfo]:
        return await asyncio.to_thread(self._list_indexes)

    def _list_indexes(self) -> list[IndexInfo]:
        with self._store.read() as connection:
            names = [
                str(row[0])
                for row in connection.execute(
                    "SELECT name FROM stackemic_vector_indexes ORDER BY name"
                )
            ]
            return [_describe(load_index(connection, name)) for name in names]

    async def get_index_info(self, name: str) -> IndexInfo:
        return await asyncio.to_thread(self._get_index_info, name)

    def _get_index_info(self, name: str) -> IndexInfo:
        with self._store.read() as connection:
            return _describe(load_index(connection, name))

    async def ensure_fts_index(self, index_name: str, field: str, **config: Any) -> None:
        await asyncio.to_thread(self._ensure_fts_index, index_name, field, config)

    def _ensure_fts_index(self, index_name: str, field: str, config: dict[str, Any]) -> None:
        name = str(config.pop("name", None) or f"{field}_idx")
        tokenize = text.tokenizer(config)
        with self._store.write() as connection:
            index = load_index(connection, index_name)
            existing = _secondary(index, name)
            if existing is not None:
                if existing.kind != "fts" or existing.field != field:
                    raise VectorError(
                        f"Index '{name}' exists but is not the declared "
                        f"FTS index for field '{field}'"
                    )
                return
            index.column(field)
            if index.fields[field] != "str":
                raise VectorError(f"Full-text field '{field}' of '{index_name}' must hold text")
            entry = _add_secondary(connection, index, name, field, "fts")
            text.create(connection, index, entry, tokenize)

    async def ensure_filter_indexes(self, index_name: str, indexes: Mapping[str, str]) -> None:
        await asyncio.to_thread(self._ensure_filter_indexes, index_name, dict(indexes))

    def _ensure_filter_indexes(self, index_name: str, indexes: dict[str, str]) -> None:
        for field, kind in indexes.items():
            if kind not in {"btree", "bitmap"}:
                raise ValueError(
                    f"Filter index kind for field '{field}' must be 'btree' or 'bitmap', "
                    f"got {kind!r}"
                )
        with self._store.read() as connection:
            index = load_index(connection, index_name)
            if all(_filter_index_kind(index, field) == kind for field, kind in indexes.items()):
                return
        with self._store.write() as connection:
            index = load_index(connection, index_name)
            for field, kind in sorted(indexes.items()):
                known = _filter_index_kind(index, field)
                if known is None:
                    column = index.column(field)
                    entry = _add_secondary(connection, index, f"{field}_idx", field, kind)
                    connection.execute(
                        f"CREATE INDEX {index.physical(entry)} ON {index.rows}({column}, _to)"
                        " WHERE _to IS NULL"
                    )
                elif known != kind:  # SQLite has one kind of index; keep the declared name
                    connection.execute(
                        "UPDATE stackemic_vector_secondary SET kind = ?"
                        " WHERE index_id = ? AND name = ?",
                        (kind, index.id, f"{field}_idx"),
                    )

    async def optimize_index(
        self, index_name: str, *, cleanup_older_than: timedelta | None = None
    ) -> None:
        if cleanup_older_than is not None:
            if not isinstance(cleanup_older_than, timedelta):
                raise TypeError("cleanup_older_than must be a timedelta or None")
            if cleanup_older_than < timedelta(0):
                raise ValueError("cleanup_older_than must not be negative")
        await asyncio.to_thread(self._optimize_index, index_name, cleanup_older_than)

    def _optimize_index(self, index_name: str, cleanup_older_than: timedelta | None) -> None:
        retention = self._retention if cleanup_older_than is None else cleanup_older_than
        removed = _PURGE_ROWS
        while removed == _PURGE_ROWS:  # short transactions let other writers in between
            with self._store.write() as connection:
                removed = _purge(connection, load_index(connection, index_name), retention)
        if cleanup_older_than is None:
            return
        with self._store.write() as connection:
            index = load_index(connection, index_name)
            for entry in index.full_text:
                table = index.physical(entry)
                connection.execute(f"INSERT INTO {table}({table}) VALUES ('optimize')")
        with self._store.maintenance() as connection:
            # ``execute`` frees one page and stops on Python 3.11; a script runs to the end.
            connection.executescript("PRAGMA incremental_vacuum")

    # Rows

    async def upsert_vectors(
        self,
        index_name: str,
        vectors: Iterable[Any],
        metadata: Iterable[dict[str, Any]] | None = None,
    ) -> int:
        return await asyncio.to_thread(self._upsert_vectors, index_name, vectors, metadata)

    def _upsert_vectors(
        self,
        index_name: str,
        vectors: Iterable[Any],
        metadata: Iterable[dict[str, Any]] | None,
    ) -> int:
        with self._store.write() as connection:
            index = load_index(connection, index_name)
            rows = _incoming_rows(index, vectors, metadata)
            first = list(islice(rows, _WRITE_ROWS))
            if not first:
                return 0
            index = _with_fields_of(connection, index, first)
            version = index.version + 1
            count = live = 0
            chunk = first
            while chunk:
                count += len(chunk)
                live += _write_rows(connection, index, version, chunk)
                chunk = list(islice(rows, _WRITE_ROWS))
            _commit_version(connection, index, version, live)
            _purge(connection, load_index(connection, index_name), self._retention)
        return count

    async def delete_vectors(
        self, index_name: str, ids: list[str], *, filters: Mapping[str, Any] | None = None
    ) -> int:
        return await asyncio.to_thread(self._delete_vectors, index_name, list(ids), filters)

    def _delete_vectors(
        self, index_name: str, ids: list[str], filters: Mapping[str, Any] | None
    ) -> int:
        if not ids:
            return 0
        with self._store.write() as connection:
            index = load_index(connection, index_name)
            if index.upsert_key in (filters or {}):
                raise VectorError(
                    f"Delete filters must not name the identity field '{index.upsert_key}'"
                )
            condition, values = compile_filters(index, filters)
            version = index.version + 1
            deleted = 0
            for start in range(0, len(ids), _BOUND_IDS):
                deleted += _end_rows(
                    connection, index, version, ids[start : start + _BOUND_IDS], condition, values
                )
            if deleted:
                _commit_version(connection, index, version, -deleted)
                _purge(connection, load_index(connection, index_name), self._retention)
        return deleted

    async def scan_rows(
        self,
        index_name: str,
        *,
        filters: dict[str, Any],
        fields: list[str],
        page_size: int,
        cursor: str | None,
        snapshot: str | None,
    ) -> ScanPage[Row]:
        return await asyncio.to_thread(
            self._scan_rows, index_name, filters, fields, page_size, cursor, snapshot
        )

    def _scan_rows(
        self,
        index_name: str,
        filters: dict[str, Any],
        fields: list[str],
        page_size: int,
        cursor: str | None,
        snapshot: str | None,
    ) -> ScanPage[Row]:
        require_page_size(page_size)
        signature = scan_signature(index_name, filters, fields)
        position, resumed = resume_scan(signature=signature, cursor=cursor, snapshot=snapshot)
        with self._store.read() as connection:
            index = load_index(connection, index_name)
            store = self._store.identity
            version = index.version if resumed is None else _snapshot_version(index, store, resumed)
            condition, values = compile_filters(index, filters)
            keys = [
                int(row[0])
                for row in connection.execute(
                    f"SELECT r.pk FROM {index.rows} r WHERE r.pk > ? AND r._from <= ?"
                    " AND (r._to IS NULL OR r._to > ?)"
                    + (f" AND {condition}" if condition else "")
                    + " ORDER BY r.pk LIMIT ?",
                    (position, version, version, *values, page_size + 1),
                )
            ]
            page = keys[:page_size]
            selected = fields or [*index.fields, index.vector_column]
            rows = _fetch(connection, index, page, selected)
        current = f"{store}.{index.id}.{version}"
        return ScanPage(
            items=[rows[key] for key in page],
            next_cursor=(
                encode_scan_cursor(signature=signature, snapshot=current, position=page[-1])
                if len(keys) > page_size
                else None
            ),
            snapshot=current,
        )

    # Search

    async def query(self, query: VectorQuery, **options: Any) -> SearchResults:
        return (
            await asyncio.to_thread(self._query, [query], bool(options.get("include_vectors")))
        )[0]

    async def query_many(
        self, queries: Sequence[VectorQuery], **options: Any
    ) -> list[SearchResults]:
        batch = list(queries)
        if not batch:
            return []
        require_one_batch(batch)
        return await asyncio.to_thread(self._query, batch, bool(options.get("include_vectors")))

    def _query(self, queries: list[VectorQuery], include_vectors: bool) -> list[SearchResults]:
        """Run one query, or semantic queries that share everything but their vector."""

        first = queries[0]
        index_name = bound_index_name(first)
        if first.fts_fuzziness is not None:
            raise VectorSearchModeError(
                "SQLite vectors do not support fuzzy search; use .fts(), or the LanceDB backend"
            )
        limit = _DEFAULT_LIMIT if first.limit_count is None else first.limit_count
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValueError("Vector query limit must be a positive integer")
        with self._store.read() as connection:
            index = load_index(connection, index_name)
            condition, values = compile_filters(index, first.filters)
            rankings: list[list[tuple[int, float]]] = []
            if first.mode in {"semantic", "hybrid"}:
                reader = VectorReader(connection, index, self._cache, self._store.identity)
                found = reader.nearest(_query_matrix(index, queries), limit, condition, values)
                rankings = [
                    list(zip(item.keys.tolist(), item.distances.tolist(), strict=True))
                    for item in found
                ]
            if first.mode in {"fts", "hybrid"}:
                matches = text.search(
                    connection,
                    index,
                    text=first.fts_query or "",
                    field=first.fts_field,
                    limit=limit,
                    condition=condition,
                    values=values,
                )
                if first.mode == "hybrid":
                    lists = [[key for key, _ in ranking] for ranking in (*rankings, matches)]
                    matches = text.fuse(lists)[:limit]
                rankings = [matches]
            fields = list(first.select_fields or index.fields)
            wanted = dict.fromkeys([*fields, "id"])
            wanted.pop(index.vector_column, None)
            if include_vectors:
                wanted[index.vector_column] = None
            keys = sorted({key for ranking in rankings for key, _ in ranking})
            rows = _fetch(connection, index, keys, list(wanted))
        return [_results(index, str(first.mode), ranking, rows) for ranking in rankings]


def _results(
    index: StoredIndex, mode: str, ranking: list[tuple[int, float]], rows: Mapping[int, Row]
) -> SearchResults:
    metric = {"fts": "bm25", "hybrid": "rrf"}.get(mode, index.metric)
    results = []
    for key, raw in ranking:
        score, kind = (
            semantic_score(raw, index.metric) if mode == "semantic" else relevance_score(raw, mode)
        )
        row = rows[key]
        results.append(
            SearchResult(
                id=str(row["id"]),
                score=score,
                raw_score=raw,
                metric=metric,
                score_kind=kind,
                metadata={
                    name: value
                    for name, value in row.items()
                    if name not in {"id", index.vector_column}
                },
                vector=row.get(index.vector_column),
            )
        )
    return SearchResults(results=results, total=len(results))


def _query_matrix(index: StoredIndex, queries: list[VectorQuery]) -> Matrix:
    vectors = []
    for query in queries:
        column = vector_column_for(query)
        if column != index.vector_column:
            raise VectorError(f"Vector index '{index.name}' has no vector field '{column}'")
        vectors.append(_to_float32(index, query.vector or []))
    matrix: Matrix = np.stack(vectors)
    return matrix


def _to_float32(index: StoredIndex, vector: Any) -> Matrix:
    validate_vector(vector, dimension=index.dimension, metric=index.metric)
    with np.errstate(over="ignore", under="ignore"):
        narrow: Matrix = np.asarray(vector, dtype="<f4")
    if not np.isfinite(narrow).all():
        raise VectorError("Vector values must fit in float32")
    if index.metric == "cosine" and not narrow.any():
        raise VectorError("Cosine vectors must have non-zero norm in float32")
    return narrow


def _describe(index: StoredIndex) -> IndexInfo:
    config: dict[str, Any] = dict(index.config)
    if index.upsert_key != "id":
        config["upsert_key"] = index.upsert_key
    config["actual_vector_field"] = index.vector_column
    config["actual_field_names"] = sorted([*index.fields, index.vector_column])
    config["actual_field_types"] = {
        **index.fields,
        index.vector_column: f"vector<float32,{index.dimension}>",
    }
    return IndexInfo(
        name=index.name,
        dimension=index.dimension,
        metric=index.metric,
        vector_count=index.row_count,
        config=config,
    )


def _exists(connection: sqlite3.Connection, name: str) -> bool:
    try:
        load_index(connection, name)
    except VectorIndexNotFoundError:
        return False
    return True


def _secondary(index: StoredIndex, name: str) -> SecondaryIndex | None:
    return next((entry for entry in index.secondary if entry.name == name), None)


def _filter_index_kind(index: StoredIndex, field: str) -> str | None:
    name = f"{field}_idx"
    entry = _secondary(index, name)
    if entry is None:
        return None
    if entry.kind == "fts" or entry.field != field:
        raise VectorError(f"Index '{name}' exists but is not a filter index for field '{field}'")
    return entry.kind


def _add_secondary(
    connection: sqlite3.Connection, index: StoredIndex, name: str, field: str, kind: str
) -> SecondaryIndex:
    entry_id = connection.execute(
        "INSERT INTO stackemic_vector_secondary (index_id, name, field, kind) VALUES (?, ?, ?, ?)",
        (index.id, name, field, kind),
    ).lastrowid
    return SecondaryIndex(int(entry_id or 0), name, field, kind)


def _incoming_rows(
    index: StoredIndex, vectors: Iterable[Any], metadata: Iterable[dict[str, Any]] | None
) -> Iterator[Row]:
    extra = iter(metadata) if metadata is not None else None
    for position, entry in enumerate(vectors):
        if isinstance(entry, dict):
            if index.vector_column not in entry:
                raise VectorError(
                    f"Vector row for index '{index.name}' must include "
                    f"vector column '{index.vector_column}'"
                )
            row = dict(entry)
        else:
            row = {"id": str(position), index.vector_column: entry}
        for key, value in ((next(extra, None) if extra else None) or {}).items():
            row.setdefault(key, value)
        if index.upsert_key == "id":
            row.setdefault("id", str(position))
        elif index.upsert_key not in row:
            raise VectorError(
                f"Vector row for index '{index.name}' must include upsert key '{index.upsert_key}'"
            )
        row.setdefault("id", str(row[index.upsert_key]))
        row[index.vector_column] = _to_float32(index, row[index.vector_column]).tobytes()
        yield row


def _with_fields_of(
    connection: sqlite3.Connection, index: StoredIndex, rows: list[Row]
) -> StoredIndex:
    """Add a column for each new field, unless the index belongs to a model."""

    unknown = sorted({key for row in rows for key in row} - {*index.fields, index.vector_column})
    if not unknown:
        return index
    if index.config.get("schema_fingerprint"):
        raise VectorError(
            f"Vector rows for index '{index.name}' contain undeclared fields: " + ", ".join(unknown)
        )
    fields = dict(index.fields)
    for name in unknown:
        kind = _infer_type([row.get(name) for row in rows])
        connection.execute(
            f"ALTER TABLE {index.rows} ADD COLUMN c{len(fields)} {_COLUMN_TYPES[kind]}"
        )
        fields[name] = kind
    connection.execute(
        "UPDATE stackemic_vector_indexes SET fields = ? WHERE id = ?",
        (json.dumps(list(fields.items())), index.id),
    )
    return load_index(connection, index.name)


def _infer_type(values: list[Any]) -> str:
    kinds = {type(value) for value in values if value is not None}
    if kinds == {bool}:
        return "bool"
    if kinds == {int}:
        return "int"
    if kinds and kinds <= {int, float}:
        return "float"
    if kinds and kinds <= {list, tuple}:
        return "list"
    return "str"


def _write_rows(
    connection: sqlite3.Connection, index: StoredIndex, version: int, chunk: list[Row]
) -> int:
    """Add rows, end the rows that they replace, and return the change of the row count."""

    known = {*index.fields, index.vector_column}
    late = sorted({key for row in chunk for key in row} - known)
    if late:
        raise VectorError("Vector row fields introduced after the first chunk: " + ", ".join(late))
    latest = {_stored_value(index, index.upsert_key, row[index.upsert_key]): row for row in chunk}
    if None in latest:
        raise VectorError(f"Upsert key '{index.upsert_key}' of '{index.name}' must not be null")
    ids = list(latest)
    ended = sum(
        _end_rows(connection, index, version, ids[start : start + _BOUND_IDS], "", ())
        for start in range(0, len(ids), _BOUND_IDS)
    )
    row = connection.execute("SELECT seq FROM sqlite_sequence WHERE name = ?", (index.rows,))
    first = int((row.fetchone() or (0,))[0]) + 1
    columns = ", ".join(f"c{position}" for position in range(len(index.fields)))
    connection.executemany(
        f"INSERT INTO {index.rows} (pk, _from, {columns}) VALUES (?, ?{', ?' * len(index.fields)})",
        (
            (
                key,
                version,
                *(_stored_value(index, name, item.get(name)) for name in index.fields),
            )
            for key, item in enumerate(latest.values(), first)
        ),
    )
    connection.executemany(
        f"INSERT INTO {index.vectors} (pk, vector) VALUES (?, ?)",
        ((key, item[index.vector_column]) for key, item in enumerate(latest.values(), first)),
    )
    text.add(connection, index, first, first + len(latest) - 1)
    return len(latest) - ended


def _end_rows(
    connection: sqlite3.Connection,
    index: StoredIndex,
    version: int,
    ids: list[Any],
    condition: str,
    values: tuple[Any, ...],
) -> int:
    keys = [
        int(row[0])
        for row in connection.execute(
            f"SELECT r.pk FROM {index.rows} r WHERE r._to IS NULL"
            f" AND r.{index.column(index.upsert_key)} IN ({', '.join('?' * len(ids))})"
            + (f" AND {condition}" if condition else ""),
            (*ids, *values),
        )
    ]
    text.remove(connection, index, keys)
    connection.executemany(
        f"UPDATE {index.rows} SET _to = ? WHERE pk = ?", ((version, key) for key in keys)
    )
    return len(keys)


def _stored_value(index: StoredIndex, name: str, value: Any) -> Any:
    kind = index.fields[name]
    if value is None:
        return None
    if kind == "str" and isinstance(value, str):
        return value
    if kind == "bool" and isinstance(value, bool):
        return int(value)
    if kind == "int" and type(value) is int and -(2**63) <= value < 2**63:
        return value
    if kind == "float" and type(value) in {int, float} and not math.isnan(value):
        return float(value)
    if kind == "list" and isinstance(value, (list, tuple)):
        return json.dumps(list(value))
    raise VectorError(
        f"Field '{name}' of vector index '{index.name}' holds {kind} values, "
        f"got {type(value).__name__} {value!r:.40}"
    )


def _loaded_value(kind: str, value: Any) -> Any:
    if value is None:
        return None
    if kind == "bool":
        return bool(value)
    if kind == "list":
        return json.loads(value)
    return value


def _fetch(
    connection: sqlite3.Connection, index: StoredIndex, keys: list[int], fields: list[str]
) -> dict[int, Row]:
    """Read the named fields of rows by key. The vector field gives a list of floats."""

    with_vector = index.vector_column in fields
    kinds = [index.fields.get(name) for name in fields]
    columns = ", ".join(
        ["r.pk"]
        + [
            "v.vector" if name == index.vector_column else f"r.{index.column(name)}"
            for name in fields
        ]
    )
    join = f" JOIN {index.vectors} v ON v.pk = r.pk" if with_vector else ""
    rows = connection.execute(
        f"SELECT {columns} FROM {index.rows} r{join}"
        " WHERE r.pk IN (SELECT value FROM json_each(?))",
        (json.dumps(keys),),
    )
    return {
        int(row[0]): {
            name: np.frombuffer(value, dtype="<f4").tolist()
            if kind is None
            else _loaded_value(kind, value)
            for name, kind, value in zip(fields, kinds, row[1:], strict=True)
        }
        for row in rows
    }


def _commit_version(
    connection: sqlite3.Connection, index: StoredIndex, version: int, added: int
) -> None:
    connection.execute(
        "UPDATE stackemic_vector_indexes SET version = ?, row_count = row_count + ? WHERE id = ?",
        (version, added, index.id),
    )
    connection.execute(
        "INSERT INTO stackemic_vector_versions VALUES (?, ?, ?)", (index.id, version, time.time())
    )


def _purge(connection: sqlite3.Connection, index: StoredIndex, retention: timedelta) -> int:
    """Forget the versions older than ``retention``, and remove rows that no version shows."""

    cutoff = time.time() - retention.total_seconds()
    row = connection.execute(
        "SELECT max(version) FROM stackemic_vector_versions"
        " WHERE index_id = ? AND committed_at <= ?",
        (index.id, cutoff),
    ).fetchone()
    oldest = max(index.oldest_version, int(row[0] or 0))
    if oldest > index.oldest_version:
        connection.execute(
            "UPDATE stackemic_vector_indexes SET oldest_version = ? WHERE id = ?",
            (oldest, index.id),
        )
        connection.execute(
            "DELETE FROM stackemic_vector_versions WHERE index_id = ? AND version < ?",
            (index.id, oldest),
        )
    keys = connection.execute(
        f"SELECT pk FROM {index.rows} WHERE _to <= ? LIMIT {_PURGE_ROWS}", (oldest,)
    ).fetchall()
    for table in (index.rows, index.vectors):
        connection.executemany(f"DELETE FROM {table} WHERE pk = ?", keys)
    return len(keys)


def _snapshot_version(index: StoredIndex, store: str, snapshot: str) -> int:
    prefix, _, version = snapshot.rpartition(".")
    if (
        prefix != f"{store}.{index.id}"
        or not version.isdigit()
        or not index.oldest_version <= int(version) <= index.version
    ):
        raise VectorError("Vector scan snapshot is unavailable")
    return int(version)


__all__ = ["SQLiteVectorBackend"]
