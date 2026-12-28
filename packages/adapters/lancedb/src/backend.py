from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from datetime import timedelta
from typing import Any, Dict, List, Optional, ParamSpec, TypeVar

import pyarrow as pa  # type: ignore[import-untyped]  # pyarrow ships no type stubs
from stackemic.vectors.backend import (
    IndexInfo,
    SearchResult,
    SearchResults,
    VectorError,
    VectorIndexNotFoundError,
)
from stackemic.vectors.query import VectorQuery
from stackemic.vectors.results import ScanPage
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

from .query import compile_structured_filter, compile_vector_query

_P = ParamSpec("_P")
_R = TypeVar("_R")
_ARROW_TYPES = {"bool": pa.bool_, "int": pa.int64, "float": pa.float64, "str": pa.string}


class _LazyLanceDB:
    """Lazy lancedb dependency resolver.

    Import is deferred to first access so the module loads without
    requiring ``lancedb`` at import time.
    """

    _module: Optional[Any] = None

    @classmethod
    def resolve(cls) -> Any:
        if cls._module is None:
            import lancedb  # type: ignore[import-untyped]

            cls._module = lancedb
        return cls._module

    @classmethod
    def connect(cls, uri: str, **kwargs: Any) -> Any:
        return cls.resolve().connect(uri, **kwargs)


class LanceDBVectorBackend:
    """LanceDB-backed vector backend.

    Reads (queries, scans, health, index info) take no lock: LanceDB gives each reader one
    complete table version, so a read never waits for a write. Writes to one table (upsert,
    delete, optimize, index changes) run one at a time. Writes to different tables run at the
    same time. The backend takes thread locks, because routes and the node network call one
    backend from different event loops.

    Args:
        db: Optional pre-connected LanceDB database instance. When
            ``None``, the backend is not connected until the first
            operation that touches the database.
        uri: Database URI used when no ``db`` is provided.
        table_prefix: Optional prefix prepended to every table name.
        upsert_chunk_size: Maximum rows converted to one Arrow batch during upsert.
        delete_chunk_size: Maximum IDs in one delete commit. A delete of more IDs runs one
            commit per chunk.
        **connect_kwargs: Extra keyword arguments forwarded to
            ``lancedb.connect()`` when lazy-connecting.
    """

    def __init__(
        self,
        db: Any = None,
        uri: str = ".stackemic/lancedb",
        table_prefix: str = "",
        upsert_chunk_size: int = 1_000,
        delete_chunk_size: int = 10_000,
        **connect_kwargs: Any,
    ) -> None:
        _require_chunk_size("upsert_chunk_size", upsert_chunk_size)
        _require_chunk_size("delete_chunk_size", delete_chunk_size)
        self._db: Optional[Any] = db
        self._uri: str = uri
        self._table_prefix: str = table_prefix
        self._upsert_chunk_size = upsert_chunk_size
        self._delete_chunk_size = delete_chunk_size
        self._connect_kwargs: Dict[str, Any] = connect_kwargs
        self._connect_lock = threading.Lock()
        self._table_locks_guard = threading.Lock()
        self._table_locks: Dict[str, threading.Lock] = {}

    async def _run_sync(
        self,
        func: Callable[_P, _R],
        *args: _P.args,
        **kwargs: _P.kwargs,
    ) -> _R:
        """Run a read in a worker thread. A read takes no lock."""

        return await asyncio.to_thread(func, *args, **kwargs)

    async def _run_exclusive(
        self,
        index_name: str,
        func: Callable[_P, _R],
        *args: _P.args,
        **kwargs: _P.kwargs,
    ) -> _R:
        """Run a write in a worker thread, one at a time per table."""

        table_lock = self._table_lock(self.resolve_table_name(index_name))

        def locked() -> _R:
            with table_lock:
                return func(*args, **kwargs)

        return await asyncio.to_thread(locked)

    def _table_lock(self, resolved_name: str) -> threading.Lock:
        with self._table_locks_guard:
            lock = self._table_locks.get(resolved_name)
            if lock is None:
                lock = self._table_locks[resolved_name] = threading.Lock()
            return lock

    # ------------------------------------------------------------------
    # Connection lifecycle
    # ------------------------------------------------------------------

    def _ensure_connected(self) -> Any:
        """Return the database, connecting lazily if needed."""
        db = self._db
        if db is None:
            with self._connect_lock:
                if self._db is None:
                    self._db = _LazyLanceDB.connect(self._uri, **self._connect_kwargs)
                db = self._db
        return db

    # ------------------------------------------------------------------
    # Name resolution
    # ------------------------------------------------------------------

    def resolve_table_name(self, name: str) -> str:
        """Prepend the table prefix when set."""
        if self._table_prefix:
            return f"{self._table_prefix}{name}"
        return name

    # ------------------------------------------------------------------
    # Raw escape hatch
    # ------------------------------------------------------------------

    def table(self, name: str) -> Any:
        """Return a raw LanceDB table handle by resolved name.

        Args:
            name: Logical table name (prefix is prepended automatically).

        Returns:
            A ``lancedb.table.Table`` instance.
        """
        return self._ensure_connected().open_table(self.resolve_table_name(name))

    @contextlib.contextmanager
    def _existing_table(self, index_name: str) -> Iterator[None]:
        """Raise ``VectorIndexNotFoundError`` when a table failure comes from a missing table.

        LanceDB names the missing table when an open call fails. That text decides alone, because
        another task can create the table before the table list is read. The table list decides
        for every other failure: a read that races a drop fails with a backend error.
        """

        try:
            yield
        except VectorError:
            raise
        except Exception as exc:
            missing = f"Table '{self.resolve_table_name(index_name)}' was not found"
            if missing in str(exc) or not self._table_exists(index_name):
                raise VectorIndexNotFoundError(index_name) from exc
            raise

    def _open_table(self, index_name: str) -> Any:
        """Open an index table with one call, or raise ``VectorIndexNotFoundError``.

        LanceDB raises ``ValueError`` for a table that does not exist. It can list a table shortly
        before the table can be opened, so the table list does not decide here. A damaged table
        raises another error, which this keeps.
        """

        with self._existing_table(index_name):
            try:
                return self.table(index_name)
            except ValueError as exc:
                raise VectorIndexNotFoundError(index_name) from exc

    # ------------------------------------------------------------------
    # Health
    # ------------------------------------------------------------------

    async def health(self) -> Dict[str, Any]:
        """Report backend connectivity status.

        Returns:
            Dict with ``status``, ``uri``, ``connected``, and
            ``table_names`` (empty list when not yet connected).
        """
        if self._db is None:
            return {
                "status": "disconnected",
                "uri": self._uri,
                "connected": False,
                "table_names": [],
            }
        return await self._run_sync(self._health_sync)

    def _health_sync(self) -> Dict[str, Any]:
        try:
            names = self._list_table_names()
            return {
                "status": "connected",
                "uri": self._uri,
                "connected": True,
                "table_names": names,
            }
        except Exception as exc:
            return {
                "status": "error",
                "uri": self._uri,
                "connected": False,
                "error": str(exc),
            }

    async def scan_rows(
        self,
        index_name: str,
        *,
        filters: Dict[str, Any],
        fields: List[str],
        page_size: int,
        cursor: Optional[str],
        snapshot: Optional[str],
    ) -> ScanPage[Dict[str, Any]]:
        return await self._run_sync(
            self._scan_rows_sync,
            index_name,
            filters,
            fields,
            page_size,
            cursor,
            snapshot,
        )

    def _scan_rows_sync(
        self,
        index_name: str,
        filters: Dict[str, Any],
        fields: List[str],
        page_size: int,
        cursor: Optional[str],
        snapshot: Optional[str],
    ) -> ScanPage[Dict[str, Any]]:
        require_page_size(page_size)
        with self._existing_table(index_name):
            return self._scan_page(index_name, filters, fields, page_size, cursor, snapshot)

    def _scan_page(
        self,
        index_name: str,
        filters: Dict[str, Any],
        fields: List[str],
        page_size: int,
        cursor: Optional[str],
        snapshot: Optional[str],
    ) -> ScanPage[Dict[str, Any]]:
        # A scan pins its own handle to one version with ``checkout``: it never shares a handle.
        table = self._open_table(index_name)
        signature = scan_signature(index_name, filters, fields)
        offset, resumed = resume_scan(signature=signature, cursor=cursor, snapshot=snapshot)
        snapshot = resumed or str(table.version)
        try:
            table.checkout(int(snapshot))
        except (TypeError, ValueError, RuntimeError) as exc:
            raise VectorError("Vector scan snapshot is unavailable") from exc
        if str(table.version) != snapshot:
            raise VectorError("Vector scan snapshot is unavailable")
        query = table.search()
        if filters:
            query = query.where(compile_structured_filter(filters))
        if fields:
            query = query.select(fields)
        rows = query.offset(offset).limit(page_size + 1).to_list()
        items = [dict(row) for row in rows[:page_size]]
        next_cursor = (
            encode_scan_cursor(signature=signature, snapshot=snapshot, position=offset + page_size)
            if len(rows) > page_size
            else None
        )
        return ScanPage(items=items, next_cursor=next_cursor, snapshot=snapshot)

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _list_table_names(self) -> List[str]:
        db = self._ensure_connected()
        names: List[str] = []
        page_token: Optional[str] = None
        while True:
            response = db.list_tables(page_token=page_token)
            names.extend(response.tables)
            page_token = response.page_token
            if not page_token:
                return names

    def _table_exists(self, name: str) -> bool:
        resolved = self.resolve_table_name(name)
        return resolved in self._list_table_names()

    def _vector_column_from_schema(self, schema: Any) -> str:
        for field in schema:
            if isinstance(field.type, pa.FixedSizeListType):
                return str(field.name)
        return "vector"

    def _dimension_from_schema(self, schema: Any) -> int:
        for field in schema:
            if isinstance(field.type, pa.FixedSizeListType):
                return int(field.type.list_size)
        return 0

    def _schema_field_names(self, schema: Any) -> set[str]:
        return {str(field.name) for field in schema}

    def _schema_field_types(self, schema: Any) -> Dict[str, str]:
        result: Dict[str, str] = {}
        for field in schema:
            if isinstance(field.type, pa.FixedSizeListType):
                result[str(field.name)] = f"vector<float32,{field.type.list_size}>"
            elif pa.types.is_string(field.type):
                result[str(field.name)] = "str"
            elif pa.types.is_boolean(field.type):
                result[str(field.name)] = "bool"
            elif pa.types.is_integer(field.type):
                result[str(field.name)] = "int"
            elif pa.types.is_floating(field.type):
                result[str(field.name)] = "float"
            else:
                result[str(field.name)] = str(field.type)
        return result

    def _infer_metadata_type(self, values: list[Any]) -> pa.DataType:
        typed_values = [value for value in values if value is not None]
        if not typed_values:
            return pa.string()
        try:
            inferred = pa.array(typed_values).type
        except (pa.ArrowInvalid, pa.ArrowTypeError, TypeError):
            return pa.string()
        if pa.types.is_null(inferred):
            return pa.string()
        return inferred

    def _schema_metadata_value(self, schema: Any, key: str, default: str = "") -> str:
        metadata = getattr(schema, "metadata", None) or {}
        if not isinstance(metadata, dict):
            return default
        raw = metadata.get(key.encode("utf-8")) or metadata.get(key)
        if raw is None:
            return default
        if isinstance(raw, bytes):
            return raw.decode("utf-8")
        return str(raw)

    def _upsert_key_from_schema(self, schema: Any) -> str:
        return self._schema_metadata_value(schema, "upsert_key", "id") or "id"

    def _field_from_declared_schema(self, value: Any) -> pa.Field | None:
        if isinstance(value, pa.Field):
            return value
        declared = declared_field(value)
        if declared is None:
            return None
        name, type_name = declared
        return pa.field(name, _ARROW_TYPES[type_name]())

    def _ensure_schema_columns_for_rows(self, table: Any, rows: list[dict[str, Any]]) -> None:
        existing = self._schema_field_names(table.schema)
        missing = sorted({key for row in rows for key in row.keys()} - existing)
        if not missing:
            return

        fields = [
            pa.field(
                name,
                self._infer_metadata_type([row.get(name) for row in rows]),
            )
            for name in missing
        ]
        table.add_columns(fields)

    def _index_shape(self, schema: Any) -> tuple[int, str]:
        """Return the vector dimension and the metric that a table schema declares."""

        return self._dimension_from_schema(schema), self._schema_metadata_value(schema, "metric")

    def _build_index_info(self, name: str) -> IndexInfo:
        """Describe one index for the info endpoints. This counts the rows of the table."""

        with self._existing_table(name):
            tbl = self._open_table(name)
            return self._index_info_of(name, tbl, vector_count=int(tbl.count_rows()))

    def _index_info_of(self, name: str, tbl: Any, *, vector_count: int) -> IndexInfo:
        schema = tbl.schema

        dimension = self._dimension_from_schema(schema)

        metric = ""
        config: Dict[str, Any] = {}
        if schema.metadata:
            for k, v in schema.metadata.items():
                key = k.decode("utf-8")
                val = v.decode("utf-8")
                if key == "metric":
                    metric = val
                else:
                    config[key] = val
        config["actual_vector_field"] = self._vector_column_from_schema(schema)
        config["actual_field_names"] = sorted(self._schema_field_names(schema))
        config["actual_field_types"] = self._schema_field_types(schema)

        return IndexInfo(
            name=name,
            dimension=dimension,
            metric=metric,
            vector_count=vector_count,
            config=config,
        )

    # ------------------------------------------------------------------
    # VectorBackend protocol — index metadata
    # ------------------------------------------------------------------

    async def create_index(
        self,
        name: str,
        dimension: int,
        metric: str = "cosine",
        **config: Any,
    ) -> IndexInfo:
        return await self._run_exclusive(
            name,
            self._create_index_sync,
            name,
            dimension,
            metric,
            dict(config),
        )

    def _create_index_sync(
        self,
        name: str,
        dimension: int,
        metric: str,
        config: Dict[str, Any],
    ) -> IndexInfo:
        if isinstance(dimension, bool) or not isinstance(dimension, int) or dimension <= 0:
            raise ValueError("Vector index dimension must be a positive integer")
        if metric not in {"cosine", "l2", "dot"}:
            raise ValueError("Vector index metric must be 'cosine', 'l2', or 'dot'")
        resolved = self.resolve_table_name(name)
        db = self._ensure_connected()
        vector_column = str(config.pop("vector_column", "vector"))
        upsert_key = str(config.pop("upsert_key", "id") or "id")
        schema_fields = list(config.pop("schema_fields", []) or [])

        fields = [
            pa.field(vector_column, pa.list_(pa.float32(), dimension)),
            pa.field("id", pa.string()),
        ]
        existing_names = {field.name for field in fields}
        if upsert_key not in existing_names:
            fields.append(pa.field(upsert_key, pa.string()))
            existing_names.add(upsert_key)
        for raw_field in schema_fields:
            field = self._field_from_declared_schema(raw_field)
            if field is None or field.name in existing_names:
                continue
            fields.append(field)
            existing_names.add(field.name)

        schema = pa.schema(fields)

        meta: Dict[str, str] = {"metric": metric}
        if upsert_key != "id":
            meta["upsert_key"] = upsert_key
        for k, v in config.items():
            meta[k] = str(v)
        schema = schema.with_metadata(meta)

        db.create_table(resolved, data=[], schema=schema)

        return IndexInfo(
            name=name,
            dimension=dimension,
            metric=metric,
            vector_count=0,
            config=dict(config),
        )

    async def delete_index(self, name: str) -> None:
        await self._run_exclusive(name, self._delete_index_sync, name)

    async def ensure_fts_index(
        self,
        index_name: str,
        field: str,
        **config: Any,
    ) -> None:
        await self._run_exclusive(
            index_name,
            self._ensure_fts_index_sync,
            index_name,
            field,
            dict(config),
        )

    def _ensure_fts_index_sync(
        self,
        index_name: str,
        field: str,
        config: Dict[str, Any],
    ) -> None:
        from lancedb.index import FTS  # type: ignore[import-untyped]

        table = self._open_table(index_name)
        config.setdefault("stem", False)
        expected_name = str(config.pop("name", None) or f"{field}_idx")
        for index in table.list_indices():
            if str(getattr(index, "name", "")) != expected_name:
                continue
            index_type = str(getattr(index, "index_type", ""))
            columns = list(getattr(index, "columns", []) or [])
            if index_type != "FTS" or columns != [field]:
                raise VectorError(
                    f"Index '{expected_name}' exists but is not the declared "
                    f"FTS index for field '{field}'"
                )
            return
        # LanceDB reads the column of a full-text index from the first argument.
        table.create_index(field, config=FTS(**config), name=expected_name, replace=False)

    async def ensure_filter_indexes(
        self,
        index_name: str,
        indexes: Mapping[str, str],
    ) -> None:
        await self._run_exclusive(
            index_name,
            self._ensure_filter_indexes_sync,
            index_name,
            dict(indexes),
        )

    def _ensure_filter_indexes_sync(self, index_name: str, indexes: Dict[str, str]) -> None:
        from lancedb.index import Bitmap, BTree  # type: ignore[import-untyped]

        configs = {"btree": BTree, "bitmap": Bitmap}
        for field, kind in indexes.items():
            if kind not in configs:
                raise ValueError(
                    f"Filter index kind for field '{field}' must be 'btree' or 'bitmap', "
                    f"got {kind!r}"
                )
        table = self._open_table(index_name)
        existing = {str(getattr(index, "name", "")): index for index in table.list_indices()}
        for field, kind in sorted(indexes.items()):
            name = f"{field}_idx"
            index = existing.get(name)
            if index is not None:
                index_type = str(getattr(index, "index_type", "")).lower()
                columns = list(getattr(index, "columns", []) or [])
                if columns != [field] or index_type not in configs:
                    raise VectorError(
                        f"Index '{name}' exists but is not a filter index for field '{field}'"
                    )
                if index_type == kind:
                    continue
            # LanceDB reads the column of a scalar index from the first argument.
            table.create_index(field, config=configs[kind](), name=name, replace=True)

    async def optimize_index(
        self,
        index_name: str,
        *,
        cleanup_older_than: Optional[timedelta] = None,
    ) -> None:
        if cleanup_older_than is not None:
            if not isinstance(cleanup_older_than, timedelta):
                raise TypeError("cleanup_older_than must be a timedelta or None")
            if cleanup_older_than < timedelta(0):
                raise ValueError("cleanup_older_than must not be negative")
        await self._run_exclusive(
            index_name, self._optimize_index_sync, index_name, cleanup_older_than
        )

    def _optimize_index_sync(
        self, index_name: str, cleanup_older_than: Optional[timedelta]
    ) -> None:
        # ``None`` keeps the LanceDB retention of seven days.
        self._open_table(index_name).optimize(cleanup_older_than=cleanup_older_than)

    def _delete_index_sync(self, name: str) -> None:
        resolved = self.resolve_table_name(name)
        db = self._ensure_connected()

        if resolved not in self._list_table_names():
            raise VectorIndexNotFoundError(name)

        db.drop_table(resolved)

    async def list_indexes(self) -> List[IndexInfo]:
        return await self._run_sync(self._list_indexes_sync)

    def _list_indexes_sync(self) -> List[IndexInfo]:
        names = self._list_table_names()
        prefix = self._table_prefix
        result: List[IndexInfo] = []

        for physical_name in names:
            if prefix and not physical_name.startswith(prefix):
                continue
            logical = physical_name[len(prefix) :] if prefix else physical_name
            try:
                result.append(self._build_index_info(logical))
            except VectorIndexNotFoundError:
                continue  # dropped after the table list was read

        return result

    async def get_index_info(self, name: str) -> IndexInfo:
        return await self._run_sync(self._get_index_info_sync, name)

    def _get_index_info_sync(self, name: str) -> IndexInfo:
        return self._build_index_info(name)

    async def upsert_vectors(
        self,
        index_name: str,
        vectors: Iterable[Any],
        metadata: Optional[Iterable[Dict[str, Any]]] = None,
    ) -> int:
        return await self._run_exclusive(
            index_name,
            self._upsert_vectors_sync,
            index_name,
            vectors,
            metadata,
        )

    def _upsert_vectors_sync(
        self,
        index_name: str,
        vectors: Iterable[Any],
        metadata: Optional[Iterable[Dict[str, Any]]] = None,
    ) -> int:
        tbl = self._open_table(index_name)
        schema = tbl.schema
        vector_column = self._vector_column_from_schema(schema)
        dimension = self._dimension_from_schema(schema)
        upsert_key = self._upsert_key_from_schema(schema)
        metric = self._schema_metadata_value(schema, "metric")
        if metric not in {"cosine", "l2", "dot"}:
            raise VectorError(f"Vector index '{index_name}' has no supported metric identity")

        vector_iterator = iter(vectors)
        metadata_iterator = iter(metadata) if metadata is not None else None
        row_index = 0

        def next_chunk() -> List[Dict[str, Any]]:
            nonlocal row_index
            rows: List[Dict[str, Any]] = []
            while len(rows) < self._upsert_chunk_size:
                try:
                    entry = next(vector_iterator)
                except StopIteration:
                    break
                current_index = row_index
                row_index += 1
                if isinstance(entry, dict):
                    if vector_column not in entry:
                        raise VectorError(
                            f"Vector row for index '{index_name}' must include "
                            f"vector column '{vector_column}'"
                        )
                    vec = entry[vector_column]
                    row = {key: value for key, value in entry.items() if key != vector_column}
                else:
                    vec = entry
                    row = {"id": str(current_index)}

                validate_vector(vec, dimension=dimension, metric=metric)
                row[vector_column] = vec

                if metadata_iterator is not None:
                    item_metadata = next(metadata_iterator, None)
                    if item_metadata is not None:
                        for key, value in item_metadata.items():
                            if key not in row:
                                row[key] = value

                if upsert_key not in row:
                    if upsert_key == "id":
                        row["id"] = str(current_index)
                    else:
                        raise VectorError(
                            f"Vector row for index '{index_name}' must include "
                            f"upsert key '{upsert_key}'"
                        )
                if "id" not in row:
                    row["id"] = str(row[upsert_key])
                rows.append(row)
            return rows

        first_rows = next_chunk()
        if not first_rows:
            return 0
        unknown_fields = sorted(
            {key for row in first_rows for key in row.keys()} - self._schema_field_names(tbl.schema)
        )
        if unknown_fields:
            if self._schema_metadata_value(tbl.schema, "schema_fingerprint"):
                raise VectorError(
                    f"Vector rows for index '{index_name}' contain undeclared fields: "
                    + ", ".join(unknown_fields)
                )
            self._ensure_schema_columns_for_rows(tbl, first_rows)
        fields = list(tbl.schema)
        known_fields = {field.name for field in fields}
        for key in sorted({key for row in first_rows for key in row} - known_fields):
            fields.append(
                pa.field(key, self._infer_metadata_type([row.get(key) for row in first_rows]))
            )
        batch_schema = pa.schema(fields, metadata=getattr(tbl.schema, "metadata", None))
        allowed_fields = set(batch_schema.names)

        def record_batches() -> Iterator[pa.RecordBatch]:
            rows = first_rows
            while rows:
                extra_fields = {key for row in rows for key in row} - allowed_fields
                if extra_fields:
                    raise VectorError(
                        "Vector row fields introduced after the first chunk: "
                        + ", ".join(sorted(extra_fields))
                    )
                yield pa.RecordBatch.from_pylist(rows, schema=batch_schema)
                rows = next_chunk()

        tbl.merge_insert(
            on=upsert_key
        ).when_matched_update_all().when_not_matched_insert_all().execute(record_batches())
        return row_index

    async def delete_vectors(
        self,
        index_name: str,
        ids: List[str],
        *,
        filters: Optional[Mapping[str, Any]] = None,
    ) -> int:
        return await self._run_exclusive(
            index_name, self._delete_vectors_sync, index_name, list(ids), filters
        )

    def _delete_vectors_sync(
        self,
        index_name: str,
        ids: List[str],
        filters: Optional[Mapping[str, Any]],
    ) -> int:
        if not ids:
            return 0
        tbl = self._open_table(index_name)
        upsert_key = self._upsert_key_from_schema(tbl.schema)
        scope = dict(filters or {})
        if upsert_key in scope:
            raise VectorError(f"Delete filters must not name the identity field '{upsert_key}'")
        deleted = 0
        for start in range(0, len(ids), self._delete_chunk_size):
            chunk = ids[start : start + self._delete_chunk_size]
            result = tbl.delete(compile_structured_filter({upsert_key: chunk, **scope}))
            reported = getattr(result, "num_deleted_rows", None)
            deleted += reported if isinstance(reported, int) else len(chunk)
        return deleted

    async def query(
        self,
        query: VectorQuery,
        **options: Any,
    ) -> SearchResults:
        return await self._run_sync(
            self._query_sync,
            query,
            bool(options.get("include_vectors", False)),
        )

    async def query_many(
        self,
        queries: Sequence[VectorQuery],
        **options: Any,
    ) -> List[SearchResults]:
        normalized = list(queries)
        if not normalized:
            return []
        return await self._run_sync(
            self._query_many_sync,
            normalized,
            bool(options.get("include_vectors", False)),
        )

    def _query_sync(
        self,
        query: VectorQuery,
        include_vectors: bool = False,
    ) -> SearchResults:
        index_name = bound_index_name(query)
        with self._existing_table(index_name):
            tbl = self._open_table(index_name)
            dimension, metric = self._index_shape(tbl.schema)
            if query.mode in {"semantic", "hybrid"}:
                validate_vector(query.vector or [], dimension=dimension, metric=metric)
            rows = compile_vector_query(tbl, query, metric=metric).to_list()
        return self._search_results_from_rows(
            query,
            rows,
            metric=metric,
            include_vectors=include_vectors,
        )

    def _query_many_sync(
        self,
        queries: Sequence[VectorQuery],
        include_vectors: bool = False,
    ) -> List[SearchResults]:
        index_name = require_one_batch(queries)
        vectors = [query.vector or [] for query in queries]
        with self._existing_table(index_name):
            tbl = self._open_table(index_name)
            dimension, metric = self._index_shape(tbl.schema)
            for vector in vectors:
                validate_vector(vector, dimension=dimension, metric=metric)
            rows = compile_vector_query(tbl, queries[0], metric=metric, vectors=vectors).to_list()
        grouped: List[List[Dict[str, Any]]] = [[] for _ in queries]
        for row in rows:
            index = row.get("query_index")
            if not isinstance(index, int) or not 0 <= index < len(grouped):
                raise VectorError("Vector batch result contains invalid query_index")
            grouped[index].append(row)
        return [
            self._search_results_from_rows(
                query,
                group,
                metric=metric,
                include_vectors=include_vectors,
            )
            for query, group in zip(queries, grouped, strict=True)
        ]

    def _search_results_from_rows(
        self,
        query: VectorQuery,
        rows: Sequence[Dict[str, Any]],
        *,
        metric: str,
        include_vectors: bool,
    ) -> SearchResults:
        vector_column = vector_column_for(query)
        results: List[SearchResult] = []
        for row in rows:
            score, raw_score, score_kind = _row_score(row, query.mode, metric)
            metadata = {
                k: v
                for k, v in row.items()
                if k
                not in {
                    "id",
                    vector_column,
                    "_distance",
                    "_score",
                    "_relevance_score",
                    "query_index",
                }
            }
            results.append(
                SearchResult(
                    id=str(row.get("id", "")),
                    score=float(score),
                    raw_score=raw_score,
                    metric=(
                        metric
                        if query.mode == "semantic"
                        else "bm25"
                        if query.mode == "fts"
                        else "rrf"
                    ),
                    score_kind=score_kind,
                    metadata=metadata,
                    vector=(
                        list(row[vector_column])
                        if include_vectors and vector_column in row
                        else None
                    ),
                )
            )

        return SearchResults(results=results, total=len(results))


def _require_chunk_size(name: str, value: object) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be a positive integer")
    if value <= 0:
        raise ValueError(f"{name} must be a positive integer")


def _row_score(row: Mapping[str, Any], mode: str | None, metric: str) -> tuple[float, float, str]:
    """Return the score, the raw LanceDB value, and the kind of score of one row."""

    if mode == "semantic":
        if "_distance" not in row:
            raise VectorError("Semantic vector result is missing _distance")
        raw = float(row["_distance"])
        score, kind = semantic_score(raw, metric)
    elif mode in {"fts", "hybrid"}:
        value = row.get("_relevance_score", row.get("_score"))
        if value is None:
            raise VectorError(f"{mode} vector result is missing relevance score")
        raw = float(value)
        score, kind = relevance_score(raw, mode)
    else:
        raise VectorError("Vector result has no supported search mode")
    return score, raw, kind


__all__ = [
    "LanceDBVectorBackend",
    "_LazyLanceDB",
]
