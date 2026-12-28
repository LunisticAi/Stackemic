"""Replicated vectors: every vector write is a row of ``_stackemic_vectors``.

``ReplicatedVectorBackend`` is the vector backend that application code sees on a network. It
writes each vector as a replicated row, then makes the local index equal to the rows. The
embedding is computed once, by the node that writes the vector. ``VectorReplica`` is the only
writer of the local index: it reads the rows, local and remote, and upserts or deletes the
matching vectors, so every node ends with an index equal to the rows.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import threading
import time
from typing import TYPE_CHECKING, Any, Iterable, Mapping, Sequence, cast

from sqlalchemy import func, select

from stackemic.core.contracts.changes import RowChange
from stackemic.core.identity.tenancy import current_tenant
from stackemic.core.session.proxy import Session
from stackemic.mesh import NetworkTransactionError
from stackemic.mesh.schema import VECTORS_TABLE
from stackemic.mesh.values import decode_value, encode_value
from stackemic.vectors.backend import (
    VectorDimensionMismatchError,
    VectorError,
    VectorIndexNotFoundError,
)
from stackemic.vectors.model import VectorModel
from stackemic.vectors.sync import VectorSync, _model_has_fts

if TYPE_CHECKING:
    from .runtime import NetworkRuntime

logger = logging.getLogger("stackemic.vectors.sync")

MAX_RETRY_SECONDS = 30.0
SCAN_PAGE_ROWS = 1000


def vector_row_id(index_name: str, key: str) -> str:
    """The primary key of the replicated row of one vector: a hash of the index and the key."""

    return hashlib.sha256(f"{index_name}\0{key}".encode()).hexdigest()


def _plain(value: Any) -> Any:
    tolist = getattr(value, "tolist", None)
    return tolist() if callable(tolist) else value


def encode_payload(row: Mapping[str, Any]) -> str:
    """The row as canonical JSON text, field by field."""

    return json.dumps(
        {name: encode_value(_plain(value)) for name, value in row.items()},
        sort_keys=True,
        separators=(",", ":"),
    )


def decode_payload(text: str) -> dict[str, Any]:
    raw = json.loads(text)
    if not isinstance(raw, dict):
        raise VectorError("replicated vector payload is not an object")
    return {name: decode_value(value) for name, value in raw.items()}


def _in_scope(payload: str | None, scope: Mapping[str, Any]) -> bool:
    """Whether a replicated row holds every field value of ``scope``.

    A deleted row has no payload. It holds nothing to delete, so it stays in scope.
    """

    if not scope or payload is None:
        return True
    row = decode_payload(payload)
    return all(row.get(name) == value for name, value in scope.items())


def _refuse_open_writes(operation: str) -> None:
    if Session.holds_write_transaction():
        raise NetworkTransactionError(
            f"{operation} needs the database writer, and this request holds uncommitted "
            "writes; call it before the request writes rows, or after Session.commit() "
            "commits them"
        )


def _check_vector(index_name: str, row: Mapping[str, Any], column: str, dimension: int) -> None:
    if column not in row:
        raise VectorError(
            f"Vector row for index '{index_name}' must include vector column '{column}'"
        )
    vector = _plain(row[column])
    if dimension > 0 and len(vector) != dimension:
        raise VectorDimensionMismatchError(dimension, len(vector))
    if not all(
        isinstance(item, (int, float)) and not isinstance(item, bool) and math.isfinite(item)
        for item in vector
    ):
        raise VectorError(f"Vector row for index '{index_name}' holds a value that is not finite")


class _CrossLoopLock:
    """An async lock that works across event loops: routes and the network run on different loops.

    A waiter polls without blocking. It never holds a worker thread, because the holder needs the
    worker threads of its loop to finish its work.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()

    async def __aenter__(self) -> "_CrossLoopLock":
        delay = 0.001
        while not self._lock.acquire(blocking=False):
            await asyncio.sleep(delay)
            delay = min(delay * 2, 0.05)
        return self

    async def __aexit__(self, *_: Any) -> None:
        self._lock.release()


def network_vector_models(app: Any) -> dict[str, type[VectorModel]]:
    """The mounted vector models whose resolved network scope is not local, by index name."""

    # Imported here: the boot package imports this package.
    from stackemic.runtime.boot.app.network_scopes import model_scope

    found: dict[str, type[VectorModel]] = {}
    for stack in tuple(getattr(app, "_stacks", ()) or ()):
        for model in tuple(getattr(stack, "get_models", lambda: ())() or ()):
            if (
                isinstance(model, type)
                and issubclass(model, VectorModel)
                and model_scope(app.config, model) != "local"
            ):
                found[model.resolve_tablename()] = model
    return found


class ReplicatedVectorBackend:
    """The vector backend of an application on a network.

    For an index with a network scope, ``upsert_vectors`` and ``delete_vectors`` write
    ``_stackemic_vectors`` rows and then wait until the local index matches them. A local index
    writes to the local backend. Every other method belongs to the local backend.
    """

    def __init__(self, local: Any, runtime: "NetworkRuntime", indexes: frozenset[str]) -> None:
        self._local = local
        self._runtime = runtime
        self._indexes = indexes

    @property
    def local(self) -> Any:
        return self._local

    def __getattr__(self, name: str) -> Any:
        # Called only for attributes this class does not define: index management, queries,
        # and the raw handles of the local backend.
        if name.startswith("__") or name in {"_local", "_runtime", "_indexes"}:
            raise AttributeError(name)
        return getattr(self._local, name)

    async def upsert_vectors(
        self,
        index_name: str,
        vectors: Iterable[Any],
        metadata: Iterable[dict[str, Any]] | None = None,
    ) -> int:
        if index_name not in self._indexes:
            count: int = await self._local.upsert_vectors(index_name, vectors, metadata)
            return count
        _refuse_open_writes("vector upsert")
        info = await self._local.get_index_info(index_name)
        upsert_key = str(info.config.get("upsert_key", "id"))
        column = str(info.config.get("actual_vector_field", "vector"))
        extras = iter(metadata) if metadata is not None else None
        rows: list[dict[str, Any]] = []
        for position, entry in enumerate(vectors):
            if not isinstance(entry, Mapping):
                raise VectorError("replicated vector rows must be dicts")
            row = dict(entry)
            if extras is not None:
                item = next(extras, None)
                for name, value in (item or {}).items():
                    row.setdefault(name, value)
            if upsert_key not in row:
                if upsert_key != "id":
                    raise VectorError(
                        f"Vector row for index '{index_name}' must include upsert key "
                        f"'{upsert_key}'"
                    )
                row["id"] = str(position)
            row.setdefault("id", str(row[upsert_key]))
            _check_vector(index_name, row, column, info.dimension)
            rows.append(row)
        if not rows:
            return 0
        tenant = current_tenant()
        row_ids = await asyncio.to_thread(self._write, index_name, upsert_key, rows, tenant)
        await cast(VectorReplica, self._runtime.vector_replica).materialize(row_ids)
        return len(rows)

    async def delete_vectors(
        self,
        index_name: str,
        ids: list[str],
        *,
        filters: Mapping[str, Any] | None = None,
    ) -> int:
        """Delete the vectors of ``ids`` that match every condition of ``filters``.

        A row outside the scope is neither marked deleted nor removed from the local index.
        Returns the number of vectors that this call deleted.
        """

        if index_name not in self._indexes:
            count: int = await self._local.delete_vectors(index_name, ids, filters=filters)
            return count
        _refuse_open_writes("vector delete")
        keys = [str(item) for item in ids]
        if not keys:
            return 0
        tenant = current_tenant()
        scope = dict(filters or {})
        marked, row_ids, unknown = await asyncio.to_thread(
            self._mark_deleted, index_name, keys, tenant, scope
        )
        deleted = marked
        if unknown:
            # No replicated row names these keys: they only exist in this node's index.
            deleted += await self._local.delete_vectors(index_name, unknown, filters=filters)
        await cast(VectorReplica, self._runtime.vector_replica).materialize(row_ids)
        return deleted

    def _write(
        self,
        index_name: str,
        upsert_key: str,
        rows: Sequence[Mapping[str, Any]],
        tenant: str | None,
    ) -> list[str]:
        # Imported here: state_rows imports the replication capture, which this package loads.
        from stackemic.runtime.state_rows import insert_row, update_row

        row_ids: list[str] = []
        with self._runtime.boundary() as session:
            for row in rows:
                key = str(row[upsert_key])
                row_id = vector_row_id(index_name, key)
                payload = encode_payload(row)
                found = (
                    session.execute(select(VECTORS_TABLE).where(VECTORS_TABLE.c.id == row_id))
                    .mappings()
                    .first()
                )
                if found is None:
                    insert_row(
                        session,
                        VECTORS_TABLE,
                        {
                            "id": row_id,
                            "index_name": index_name,
                            "key": key,
                            "tenant": tenant,
                            "payload": payload,
                            "deleted": False,
                            "updated_at": time.time(),
                        },
                        tenant=tenant,
                    )
                elif found["payload"] != payload or found["deleted"]:
                    update_row(
                        session,
                        VECTORS_TABLE,
                        row_id,
                        {"payload": payload, "deleted": False, "updated_at": time.time()},
                        tenant=tenant,
                    )
                row_ids.append(row_id)
        return row_ids

    def _mark_deleted(
        self,
        index_name: str,
        keys: Sequence[str],
        tenant: str | None,
        scope: Mapping[str, Any],
    ) -> tuple[int, list[str], list[str]]:
        """Mark the rows of ``keys`` deleted. Return how many, their row ids, and unknown keys."""

        from stackemic.runtime.state_rows import update_row

        marked = 0
        row_ids: list[str] = []
        unknown: list[str] = []
        with self._runtime.boundary() as session:
            for key in keys:
                row_id = vector_row_id(index_name, key)
                found = (
                    session.execute(select(VECTORS_TABLE).where(VECTORS_TABLE.c.id == row_id))
                    .mappings()
                    .first()
                )
                if found is None:
                    unknown.append(key)
                    continue
                if not _in_scope(found["payload"], scope):
                    continue
                if not found["deleted"]:
                    update_row(
                        session,
                        VECTORS_TABLE,
                        row_id,
                        {"payload": None, "deleted": True, "updated_at": time.time()},
                        tenant=tenant,
                    )
                    marked += 1
                row_ids.append(row_id)
        return marked, row_ids, unknown


class VectorReplica:
    """Make the local vector index equal to the rows of ``_stackemic_vectors``."""

    def __init__(self, runtime: "NetworkRuntime", local: Any) -> None:
        self._runtime = runtime
        self._local = local
        self._pending: set[str] = set()
        self._retries: dict[str, tuple[float, float]] = {}
        self._wake = asyncio.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = _CrossLoopLock()
        self._warned: set[str] = set()
        self._by_index: dict[str, type[VectorModel]] | None = None

    def _embeddings(self) -> Any:
        return getattr(self._runtime.app, "embedding_runtime", None)

    # -- models -------------------------------------------------------------------------------

    def _models(self) -> dict[str, type[VectorModel]]:
        """The mounted vector models with a network scope, by the name of their index."""

        if self._by_index is None:
            self._by_index = network_vector_models(self._runtime.app)
        return self._by_index

    # -- changes ------------------------------------------------------------------------------

    def applied(self, changes: Sequence[RowChange]) -> None:
        """Queue the vector rows that remote changes touched."""

        queued = False
        for change in changes:
            if change.table == VECTORS_TABLE.name:
                self._pending.add(change.row_id)
                queued = True
        if queued:
            self._wake_up()

    def _wake_up(self) -> None:
        """Wake the loop from any thread or event loop."""

        loop = self._loop
        if loop is None:
            self._wake.set()
        else:
            loop.call_soon_threadsafe(self._wake.set)

    def _rows(self, row_ids: Sequence[str]) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        with self._runtime.session() as session:
            for start in range(0, len(row_ids), 500):
                chunk = list(row_ids[start : start + 500])
                found.extend(
                    dict(row)
                    for row in session.execute(
                        select(VECTORS_TABLE).where(VECTORS_TABLE.c.id.in_(chunk))
                    )
                    .mappings()
                    .all()
                )
        return found

    async def materialize(self, row_ids: Iterable[str]) -> None:
        """Make the local index equal to the rows ``row_ids``. It is idempotent."""

        wanted = sorted(set(row_ids))
        if not wanted:
            return
        try:
            await self._install(wanted)
        except BaseException:
            # The rows stay recorded: the loop installs them again after a wait.
            self._retry_later(wanted)
            raise

    async def _install(self, row_ids: Sequence[str]) -> None:
        async with self._lock:
            rows = await asyncio.to_thread(self._rows, row_ids)
            await self._apply(rows)

    def _retry_later(self, row_ids: Iterable[str]) -> float:
        """Schedule ``row_ids`` again with a wait that doubles up to ``MAX_RETRY_SECONDS``."""

        interval = float(self._runtime.config.sync_interval_seconds)
        longest = interval
        for row_id in row_ids:
            previous = self._retries.get(row_id)
            delay = interval if previous is None else previous[1] * 2
            delay = min(MAX_RETRY_SECONDS, max(interval, delay))
            self._retries[row_id] = (time.monotonic() + delay, delay)
            longest = max(longest, delay)
        return longest

    async def _apply(self, rows: Sequence[Mapping[str, Any]]) -> None:
        grouped: dict[str, list[Mapping[str, Any]]] = {}
        for row in rows:
            grouped.setdefault(row["index_name"], []).append(row)
        for index_name in sorted(grouped):
            model = self._models().get(index_name)
            if model is None:
                if index_name not in self._warned:
                    self._warned.add(index_name)
                    logger.warning(
                        "vector rows of index %r are skipped: the index is local on this node "
                        "or not mounted",
                        index_name,
                    )
                continue
            items = grouped[index_name]
            await VectorSync(self._local, self._embeddings()).ensure_schema(model)
            live = [
                decode_payload(item["payload"])
                for item in items
                if not item["deleted"] and item["payload"] is not None
            ]
            gone = [
                str(item["key"]) for item in items if item["deleted"] or item["payload"] is None
            ]
            if live:
                await self._local.upsert_vectors(index_name, live)
            if gone:
                await self._local.delete_vectors(index_name, gone)
            if _model_has_fts(model):
                await self._local.optimize_index(index_name)

    # -- start check --------------------------------------------------------------------------

    async def reconcile(self) -> None:
        """Record local vectors that have no row, then rebuild an index that differs from the rows."""

        for index_name, model in sorted(self._models().items()):
            async with self._lock:
                await VectorSync(self._local, self._embeddings()).ensure_schema(model)
                await self._record_local(index_name)
                live = await asyncio.to_thread(self._live_count, index_name)
                info = await self._local.get_index_info(index_name)
                if live != info.vector_count:
                    await self._rebuild(index_name, model)

    def _live_count(self, index_name: str) -> int:
        with self._runtime.session() as session:
            return int(
                session.execute(
                    select(func.count())
                    .select_from(VECTORS_TABLE)
                    .where(
                        VECTORS_TABLE.c.index_name == index_name, VECTORS_TABLE.c.deleted.is_(False)
                    )
                ).scalar_one()
            )

    async def _scan(self, index_name: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        cursor: str | None = None
        snapshot: str | None = None
        while True:
            page = await self._local.scan_rows(
                index_name,
                filters={},
                fields=[],
                page_size=SCAN_PAGE_ROWS,
                cursor=cursor,
                snapshot=snapshot,
            )
            rows.extend(page.items)
            if page.next_cursor is None:
                return rows
            cursor, snapshot = page.next_cursor, page.snapshot

    async def local_keys(self) -> dict[str, list[str]]:
        """The keys in the local index of each vector model with a network scope."""

        found: dict[str, list[str]] = {}
        for index_name in sorted(self._models()):
            try:
                info = await self._local.get_index_info(index_name)
                rows = await self._scan(index_name)
            except VectorIndexNotFoundError:
                continue
            upsert_key = str(info.config.get("upsert_key", "id"))
            if rows:
                found[index_name] = sorted(str(row[upsert_key]) for row in rows)
        return found

    async def discard_local(self, keys: Mapping[str, list[str]]) -> None:
        """Delete vectors from the local indexes only. The caller deletes their rows."""

        for index_name, names in keys.items():
            await self._local.delete_vectors(index_name, names)

    async def _record_local(self, index_name: str) -> None:
        """Write a row for each local vector that has none, so every node receives it."""

        info = await self._local.get_index_info(index_name)
        upsert_key = str(info.config.get("upsert_key", "id"))
        local_rows = await self._scan(index_name)
        if not local_rows:
            return
        missing = await asyncio.to_thread(self._missing, index_name, upsert_key, local_rows)
        if not missing:
            return
        tenant = current_tenant()
        await asyncio.to_thread(self._record, index_name, upsert_key, missing, tenant)

    def _missing(
        self, index_name: str, upsert_key: str, rows: Sequence[Mapping[str, Any]]
    ) -> list[Mapping[str, Any]]:
        ids = {vector_row_id(index_name, str(row[upsert_key])): row for row in rows}
        known: set[str] = set()
        with self._runtime.session() as session:
            names = list(ids)
            for start in range(0, len(names), 500):
                known.update(
                    session.execute(
                        select(VECTORS_TABLE.c.id).where(
                            VECTORS_TABLE.c.id.in_(names[start : start + 500])
                        )
                    ).scalars()
                )
        return [row for row_id, row in ids.items() if row_id not in known]

    def _record(
        self,
        index_name: str,
        upsert_key: str,
        rows: Sequence[Mapping[str, Any]],
        tenant: str | None,
    ) -> None:
        from stackemic.runtime.state_rows import insert_row

        for start in range(0, len(rows), SCAN_PAGE_ROWS):
            with self._runtime.boundary() as session:
                for row in rows[start : start + SCAN_PAGE_ROWS]:
                    key = str(row[upsert_key])
                    insert_row(
                        session,
                        VECTORS_TABLE,
                        {
                            "id": vector_row_id(index_name, key),
                            "index_name": index_name,
                            "key": key,
                            "tenant": tenant,
                            "payload": encode_payload(row),
                            "deleted": False,
                            "updated_at": time.time(),
                        },
                        tenant=tenant,
                    )

    async def _rebuild(self, index_name: str, model: type[VectorModel]) -> None:
        """Upsert every live row, and delete the local keys that have no live row."""

        info = await self._local.get_index_info(index_name)
        upsert_key = str(info.config.get("upsert_key", "id"))
        wanted = await asyncio.to_thread(self._live_rows, index_name)
        live_keys = {str(row["key"]) for row in wanted}
        local_keys = {str(row[upsert_key]) for row in await self._scan(index_name)}
        stale = sorted(local_keys - live_keys)
        payloads = [decode_payload(row["payload"]) for row in wanted]
        if payloads:
            await self._local.upsert_vectors(index_name, payloads)
        if stale:
            await self._local.delete_vectors(index_name, stale)
        if _model_has_fts(model):
            await self._local.optimize_index(index_name)

    def _live_rows(self, index_name: str) -> list[dict[str, Any]]:
        with self._runtime.session() as session:
            return [
                dict(row)
                for row in session.execute(
                    select(VECTORS_TABLE).where(
                        VECTORS_TABLE.c.index_name == index_name,
                        VECTORS_TABLE.c.deleted.is_(False),
                    )
                )
                .mappings()
                .all()
            ]

    # -- loop ---------------------------------------------------------------------------------

    async def run(self) -> None:
        self._loop = asyncio.get_running_loop()
        interval = float(self._runtime.config.sync_interval_seconds)
        try:
            await self.reconcile()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("vector reconciliation failed", exc_info=True)
        while True:
            try:
                async with asyncio.timeout(interval):
                    await self._wake.wait()
            except asyncio.TimeoutError:
                pass
            self._wake.clear()
            now = time.monotonic()
            batch = set(self._pending)
            self._pending.clear()
            # A copy first: a route on another event loop may schedule a retry meanwhile.
            batch.update(row_id for row_id, (due, _) in list(self._retries.items()) if due <= now)
            if not batch:
                continue
            try:
                await self._install(sorted(batch))
            except asyncio.CancelledError:
                self._pending.update(batch)
                raise
            except Exception:
                delay = self._retry_later(batch)
                logger.warning(
                    "installing replicated vectors failed; retrying in %.1f s",
                    delay,
                    exc_info=True,
                )
            else:
                for row_id in batch:
                    self._retries.pop(row_id, None)


__all__ = [
    "ReplicatedVectorBackend",
    "VectorReplica",
    "decode_payload",
    "encode_payload",
    "vector_row_id",
]
