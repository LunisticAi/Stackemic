"""Embedded columns: outbox, sync job, and backfill.

A change to an embedded column writes a durable job in the SQL transaction of the change
(the outbox). The job embeds the current rows and upserts them into the generated vector
model, so a vector never describes a row state that was rolled back.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import uuid
import weakref
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

import sqlalchemy
from sqlalchemy import event, select

from stackemic.core.identity.tenancy import tenant_scope
from stackemic.core.models.decorators import FRAMEWORK_JOB_ATTRIBUTE, job
from stackemic.core.session.proxy import Session
from stackemic.embeddings.proxy import Embeddings

from .backend import VectorIndexNotFoundError
from .embedded import EmbeddedIndexSpec, compose_text, embedded_index_specs
from .embedded_models import resolve_embedded_model
from .proxy import Vectors

_TEXT_HASH = "sha256"

# One lock per event loop and embedded index: sync jobs of one index run one at a time, so
# the job that holds the lock last reads the latest committed rows and writes last.
_SYNC_LOCKS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Dict[tuple[type, str], asyncio.Lock]]" = weakref.WeakKeyDictionary()


def _sync_lock(model: type, index: str) -> asyncio.Lock:
    locks = _SYNC_LOCKS.setdefault(asyncio.get_running_loop(), {})
    return locks.setdefault((model, index), asyncio.Lock())


@dataclass(frozen=True)
class BackfillResult:
    """Outcome of `Vectors.backfill`: rows embedded, rows already current, vectors removed."""

    embedded: int
    unchanged: int
    deleted: int


@dataclass(frozen=True)
class _SourceRow:
    id: str
    tenant: Optional[str]
    text: str
    source_hash: str


def _spec(model: type, index: str) -> EmbeddedIndexSpec:
    for spec in embedded_index_specs(model):
        if spec.index == index:
            return spec
    raise ValueError(f"{model.__name__} has no embedded index {index!r}")


def _text_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _key_type(spec: EmbeddedIndexSpec) -> Any:
    return spec.model.__table__.c[spec.primary_key].type.python_type  # type: ignore[attr-defined]


def _source_row(spec: EmbeddedIndexSpec, row: Any) -> _SourceRow:
    text = compose_text(spec, row)
    tenant = getattr(row, spec.tenant_key) if spec.tenant_key is not None else None
    return _SourceRow(
        id=str(getattr(row, spec.primary_key)),
        tenant=None if tenant is None else str(tenant),
        text=text,
        source_hash=_text_hash(text),
    )


def _read_session(app: Any) -> Any:
    """A short own SQL session: a job runs after the commit and between job boundaries."""

    return app.database_runtime.session_local()


def _tenant(value: Optional[str]) -> Any:
    return tenant_scope(value) if value is not None else contextlib.nullcontext()


async def sync_rows(
    app: Any,
    model: type,
    index: str,
    ids: List[str],
    deleted: List[str],
    deleted_tenants: Optional[Dict[str, str]] = None,
) -> None:
    """Embed the current rows `ids` of one embedded index and remove the vectors `deleted`.

    An id without a SQL row counts as deleted. `deleted_tenants` names the tenant of each
    deleted id of a tenant-scoped model, because the row is gone. Calls for one index run one
    at a time in a process and read the rows inside the lock, so the last call writes the
    latest committed text.
    """

    async with _sync_lock(model, index):
        await _sync_rows_locked(app, model, index, ids, deleted, deleted_tenants)


async def _sync_rows_locked(
    app: Any,
    model: type,
    index: str,
    ids: List[str],
    deleted: List[str],
    deleted_tenants: Optional[Dict[str, str]],
) -> None:
    spec = _spec(model, index)
    generated = resolve_embedded_model(model, index)
    key_type = _key_type(spec)
    primary_key = getattr(model, spec.primary_key)
    gone = {str(item): (deleted_tenants or {}).get(str(item)) for item in deleted}
    found: List[_SourceRow] = []
    if ids:
        with _read_session(app) as session:
            rows = session.execute(
                select(model).where(primary_key.in_([key_type(item) for item in ids]))
            ).scalars()
            found = [_source_row(spec, row) for row in rows]
    present = {row.id for row in found}
    for item in ids:
        if item not in present:
            gone.setdefault(str(item), None)

    if found:
        vectors = await Embeddings(spec.embedding).documents([row.text for row in found])
        by_tenant: Dict[Optional[str], List[Any]] = defaultdict(list)
        for row, vector in zip(found, vectors):
            fields: Dict[str, Any] = {
                "id": row.id,
                "text": row.text,
                "source_hash": row.source_hash,
                "vector": vector,
            }
            if spec.tenant_key is not None:
                fields[spec.tenant_key] = row.tenant
            by_tenant[row.tenant].append(generated(**fields))
        for tenant, instances in by_tenant.items():
            with _tenant(tenant):
                await Vectors.add_all(instances)

    by_tenant_ids: Dict[Optional[str], List[str]] = defaultdict(list)
    for item, tenant in gone.items():
        by_tenant_ids[tenant].append(item)
    for tenant, items in by_tenant_ids.items():
        with _tenant(tenant):
            try:
                await Vectors.delete(generated, ids=items)
            except VectorIndexNotFoundError:
                pass


async def backfill(model: type, *, index: Optional[str], page_size: int) -> BackfillResult:
    """Make an embedded index equal to its SQL rows, embedding only what changed."""

    if isinstance(page_size, bool) or not isinstance(page_size, int) or page_size <= 0:
        raise ValueError("backfill() page_size must be a positive integer")
    generated = resolve_embedded_model(model, index)
    specs = embedded_index_specs(model)
    spec = next(item for item in specs if item.index == index) if index is not None else specs[0]
    session = Session.require_bound()
    tenants: List[Optional[str]] = [None]
    if spec.tenant_key is not None:
        source: Any = model
        column = source.__table__.c[spec.tenant_key]
        # A Core statement: the tenant guard of the bound session lets it list every tenant.
        sql_tenants = {
            str(value)
            for value in session.execute(select(column).distinct()).scalars()
            if value is not None
        }
        # A tenant whose last row is gone still has vectors to remove.
        vector_tenants = await _vector_tenants(generated, spec.tenant_key, page_size)
        tenants = [*sorted(sql_tenants | vector_tenants)]
    embedded = unchanged = deleted = 0
    for tenant in tenants:
        with _tenant(tenant):
            counts = await _backfill_scope(model, spec, generated, tenant, page_size)
        embedded += counts[0]
        unchanged += counts[1]
        deleted += counts[2]
    return BackfillResult(embedded, unchanged, deleted)


async def _vector_tenants(generated: Any, tenant_key: str, page_size: int) -> set[str]:
    """Return every tenant value stored in the generated index, read outside a tenant scope."""

    backend = Vectors.sync.backend
    index_name = generated.resolve_tablename()
    tenants: set[str] = set()
    cursor: Optional[str] = None
    snapshot: Optional[str] = None
    try:
        while True:
            page = await backend.scan_rows(
                index_name,
                filters={},
                fields=[tenant_key],
                page_size=page_size,
                cursor=cursor,
                snapshot=snapshot,
            )
            tenants.update(
                str(row[tenant_key]) for row in page.items if row.get(tenant_key) is not None
            )
            if page.next_cursor is None:
                return tenants
            cursor, snapshot = page.next_cursor, page.snapshot
    except VectorIndexNotFoundError:
        return tenants


async def _backfill_scope(
    model: type,
    spec: EmbeddedIndexSpec,
    generated: Any,
    tenant: Optional[str],
    page_size: int,
) -> tuple[int, int, int]:
    session = Session.require_bound()
    existing: Dict[str, str] = {}
    try:
        async for stored in Vectors.resource(generated).iter_rows(page_size=page_size):
            existing[str(stored.id)] = str(getattr(stored, "source_hash", ""))
    except VectorIndexNotFoundError:
        pass

    primary_key = getattr(model, spec.primary_key)
    last: Any = None
    seen: set[str] = set()
    embedded = unchanged = 0
    while True:
        statement = select(model).order_by(primary_key).limit(page_size)
        if tenant is not None:
            statement = statement.where(getattr(model, spec.tenant_key) == tenant)  # type: ignore[arg-type]
        if last is not None:
            statement = statement.where(primary_key > last)
        rows = list(session.execute(statement).scalars())
        if not rows:
            break
        last = getattr(rows[-1], spec.primary_key)
        sources = [_source_row(spec, row) for row in rows]
        seen.update(row.id for row in sources)
        stale = [row for row in sources if existing.get(row.id) != row.source_hash]
        unchanged += len(sources) - len(stale)
        if stale:
            vectors = await Embeddings(spec.embedding).documents([row.text for row in stale])
            instances = []
            for row, vector in zip(stale, vectors):
                fields: Dict[str, Any] = {
                    "id": row.id,
                    "text": row.text,
                    "source_hash": row.source_hash,
                    "vector": vector,
                }
                if spec.tenant_key is not None:
                    fields[spec.tenant_key] = row.tenant
                instances.append(generated(**fields))
            await Vectors.add_all(instances)
            embedded += len(stale)

    orphans = sorted(set(existing) - seen)
    if orphans:
        await Vectors.delete(generated, ids=orphans)
    return embedded, unchanged, len(orphans)


def attach_embedded_sync_job(cls: type) -> None:
    """Give a Stack class with embedded columns its private `embedded_index_sync` job."""

    if not embedded_index_specs(cls) or getattr(cls, "__table__", None) is None:
        return
    if "embedded_index_sync" in vars(cls):
        raise TypeError(f"{cls.__name__}.embedded_index_sync is reserved for Embedded columns")
    model = cls

    async def embedded_index_sync(
        self: Any,
        index: str,
        ids: list[str],
        deleted: list[str],
        deleted_tenants: dict[str, str] | None = None,
    ) -> None:
        await sync_rows(self.app, model, index, ids, deleted, deleted_tenants)
        async with self.job.finish("succeeded", "embedded index synced", {"index": index}):
            pass

    embedded_index_sync.__qualname__ = f"{cls.__qualname__}.embedded_index_sync"
    setattr(embedded_index_sync, FRAMEWORK_JOB_ATTRIBUTE, True)
    operation = job(embedded_index_sync)
    setattr(operation, FRAMEWORK_JOB_ATTRIBUTE, True)
    setattr(cls, "embedded_index_sync", operation)


def install_embedded_outbox(
    session_factory: Any, instance: Any, managed: Callable[[], bool]
) -> None:
    """Write one sync job per changed embedded index in the transaction of the change.

    `managed()` tells whether the flush runs inside a managed Stackemic transaction or a
    durable job boundary of `instance`. The runtime supplies it, so this module stays below
    the runtime layer. A flush outside both enqueues nothing; `Vectors.backfill` repairs it.
    """

    def after_flush(session: Any, _flush_context: Any) -> None:
        work: Dict[tuple[type, str], Dict[str, Any]] = {}

        def entry(model: type, spec: EmbeddedIndexSpec) -> Dict[str, Any]:
            return work.setdefault(
                (model, spec.index),
                {"ids": [], "deleted": [], "deleted_tenants": {}, "spec": spec},
            )

        for obj in session.new:
            for spec in embedded_index_specs(type(obj)):
                entry(type(obj), spec)["ids"].append(_pk(spec, obj))
        for obj in session.dirty:
            for spec in embedded_index_specs(type(obj)):
                state = sqlalchemy.inspect(obj)
                if any(state.attrs[name].history.has_changes() for name in spec.columns):
                    entry(type(obj), spec)["ids"].append(_pk(spec, obj))
        for obj in session.deleted:
            for spec in embedded_index_specs(type(obj)):
                item = entry(type(obj), spec)
                identifier = _pk(spec, obj)
                item["deleted"].append(identifier)
                if spec.tenant_key is not None:
                    item["deleted_tenants"][identifier] = str(getattr(obj, spec.tenant_key))
        if not work or not managed():
            return
        for (model, index), item in work.items():
            spec = item["spec"]
            payload: Dict[str, Any] = {
                "index": index,
                "ids": sorted(set(item["ids"]) - set(item["deleted"])),
                "deleted": sorted(set(item["deleted"])),
            }
            if item["deleted_tenants"]:
                payload["deleted_tenants"] = item["deleted_tenants"]
            # A framework job: the sync keeps each vector in its row's tenant, so it may start
            # from a tenant request, where jobs.enqueue() refuses application jobs.
            instance.jobs.enqueue_framework(
                model.embedded_index_sync,  # type: ignore[attr-defined]
                payload,
                idempotency_key=f"embedded:{spec.model.__tablename__}:{index}:{uuid.uuid4().hex}",
            )

    event.listen(session_factory, "after_flush", after_flush)


def _pk(spec: EmbeddedIndexSpec, obj: Any) -> str:
    return str(getattr(obj, spec.primary_key))
