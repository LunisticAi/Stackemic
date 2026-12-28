"""The lease rules: the only place that decides who holds a lease."""

from __future__ import annotations

import hashlib
import threading
import time
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import replace
from typing import AbstractSet, Any, Callable, Iterator, Mapping, Protocol

from sqlalchemy import select

from stackemic.mesh.leases import LeaseRecord, decode_metadata, encode_metadata
from stackemic.mesh.schema import LEASES_TABLE

from .policy import LeasePolicy

__all__ = ["LeaseAuthority", "LeaseStore", "MemoryLeaseStore", "TableLeaseStore", "lease_row_id"]


class LeaseStore(Protocol):
    """Storage for lease records."""

    def read(self, application: str, name: str) -> LeaseRecord | None: ...

    def write(self, record: LeaseRecord, *, insert: bool) -> None: ...

    def list(self, application: str, prefix: str) -> tuple[LeaseRecord, ...]: ...

    def transaction(self) -> AbstractContextManager[Any]: ...


class MemoryLeaseStore:
    """An in-process store, used for local leases."""

    def __init__(self) -> None:
        self._records: dict[tuple[str, str], LeaseRecord] = {}

    def read(self, application: str, name: str) -> LeaseRecord | None:
        return self._records.get((application, name))

    def write(self, record: LeaseRecord, *, insert: bool) -> None:
        self._records[(record.application, record.name)] = record

    def list(self, application: str, prefix: str) -> tuple[LeaseRecord, ...]:
        return tuple(
            record
            for (app, name), record in sorted(self._records.items())
            if app == application and name.startswith(prefix)
        )

    def transaction(self) -> AbstractContextManager[Any]:
        return nullcontext()


def lease_row_id(application: str, name: str) -> str:
    return hashlib.sha256(f"{application}\0{name}".encode()).hexdigest()


def record_from_row(row: Mapping[str, Any]) -> LeaseRecord:
    return LeaseRecord(
        application=row["application"],
        name=row["name"],
        token=int(row["token"]),
        holder=row["holder_node"],
        request_id=row["request_id"],
        ttl_seconds=float(row["ttl_seconds"]),
        metadata=decode_metadata(row["metadata"]),
        acquired_at=row["acquired_at"],
    )


class TableLeaseStore:
    """The replicated ``_stackemic_leases`` table: it keeps tokens across restarts."""

    def __init__(self, runtime: Any) -> None:
        self._runtime = runtime
        self._session: Any = None

    @contextmanager
    def transaction(self) -> Iterator[Any]:
        with self._runtime.boundary() as session:
            self._session = session
            try:
                yield session
            finally:
                self._session = None

    @contextmanager
    def _reader(self) -> Iterator[Any]:
        if self._session is not None:
            yield self._session
        else:
            with self._runtime.session() as session:
                yield session

    def read(self, application: str, name: str) -> LeaseRecord | None:
        with self._reader() as session:
            row = (
                session.execute(
                    select(LEASES_TABLE).where(LEASES_TABLE.c.id == lease_row_id(application, name))
                )
                .mappings()
                .first()
            )
            return record_from_row(row) if row is not None else None

    def write(self, record: LeaseRecord, *, insert: bool) -> None:
        # Imported here: state_rows imports the replication capture, which loads this package.
        from stackemic.runtime.state_rows import insert_row, update_row

        row_id = lease_row_id(record.application, record.name)
        values = {
            "application": record.application,
            "name": record.name,
            "token": record.token,
            "holder_node": record.holder,
            "request_id": record.request_id,
            "ttl_seconds": record.ttl_seconds,
            "metadata": encode_metadata(record.metadata),
            "acquired_at": record.acquired_at,
            "updated_at": time.time(),
        }
        if self._session is None:
            raise RuntimeError("TableLeaseStore.write needs an open transaction.")
        if insert:
            insert_row(self._session, LEASES_TABLE, {"id": row_id, **values})
        else:
            update_row(self._session, LEASES_TABLE, row_id, values)

    def list(self, application: str, prefix: str) -> tuple[LeaseRecord, ...]:
        with self._reader() as session:
            rows = (
                session.execute(
                    select(LEASES_TABLE)
                    .where(LEASES_TABLE.c.application == application)
                    .order_by(LEASES_TABLE.c.name)
                )
                .mappings()
                .all()
            )
            return tuple(record_from_row(r) for r in rows if r["name"].startswith(prefix))


def _key(record: LeaseRecord) -> tuple[str, str, int]:
    return (record.application, record.name, record.token)


class LeaseAuthority:
    """Grant, renew, and release leases. Deadlines live in memory, tokens live in the store.

    After a restart, a held lease counts as held for its full ttl from the start of the
    authority, so no node takes it before every earlier holder has stopped. The policy gives
    a reserved name only to a caller with one of its permissions.
    """

    def __init__(
        self,
        store: LeaseStore,
        *,
        clock: Callable[[], float],
        grace_seconds: float,
        policy: LeasePolicy | None = None,
    ) -> None:
        self._store = store
        self._clock = clock
        self._grace = float(grace_seconds)
        self._policy = policy if policy is not None else LeasePolicy()
        self._started_at = clock()
        self._deadlines: dict[tuple[str, str, int], float] = {}
        self._lock = threading.Lock()

    def acquire(
        self,
        application: str,
        name: str,
        holder: str,
        request_id: str,
        ttl_seconds: float,
        metadata: Mapping[str, Any],
        *,
        permissions: AbstractSet[str] = frozenset(),
    ) -> LeaseRecord | None:
        self._policy.check(name, permissions)
        with self._lock, self._store.transaction():
            now = self._clock()
            record = self._store.read(application, name)
            if record is not None and record.holder is not None:
                if record.holder == holder and record.request_id == request_id:
                    self._deadlines[_key(record)] = now + record.ttl_seconds
                    return record
                deadline = self._deadlines.get(_key(record), self._started_at + record.ttl_seconds)
                if now < deadline + self._grace:
                    return None
            token = (record.token if record is not None else 0) + 1
            granted = LeaseRecord(
                application=application,
                name=name,
                token=token,
                holder=holder,
                request_id=request_id,
                ttl_seconds=float(ttl_seconds),
                metadata=dict(metadata),
                acquired_at=time.time(),
            )
            self._store.write(granted, insert=record is None)
            if record is not None:
                self._deadlines.pop(_key(record), None)
            self._deadlines[_key(granted)] = now + granted.ttl_seconds
            return granted

    def renew(
        self,
        application: str,
        name: str,
        holder: str,
        token: int,
        request_id: str,
        *,
        permissions: AbstractSet[str] = frozenset(),
    ) -> bool:
        # A holder without the permission keeps its deadline: the lease ends there, or at its release.
        if not self._policy.allows(name, permissions):
            return False
        with self._lock, self._store.transaction():
            record = self._store.read(application, name)
            if not _matches(record, holder, token, request_id):
                return False
            assert record is not None
            now = self._clock()
            deadline = self._deadlines.get(_key(record))
            if deadline is not None and now >= deadline:
                return False
            self._deadlines[_key(record)] = now + record.ttl_seconds
            return True

    def release(
        self, application: str, name: str, holder: str, token: int, request_id: str
    ) -> bool:
        with self._lock, self._store.transaction():
            record = self._store.read(application, name)
            if not _matches(record, holder, token, request_id):
                return False
            assert record is not None
            self._store.write(_freed(record, token=record.token), insert=False)
            self._deadlines.pop(_key(record), None)
            return True

    def force_release(self, application: str, name: str) -> LeaseRecord | None:
        """Free a lease and raise its token. The old holder runs until its own deadline."""
        with self._lock, self._store.transaction():
            record = self._store.read(application, name)
            if record is None:
                return None
            freed = _freed(record, token=record.token + 1)
            self._store.write(freed, insert=False)
            self._deadlines.pop(_key(record), None)
            return freed

    def get(self, application: str, name: str) -> LeaseRecord | None:
        with self._lock:
            return self._store.read(application, name)

    def list(self, application: str, prefix: str = "") -> tuple[LeaseRecord, ...]:
        with self._lock:
            return self._store.list(application, prefix)


def _matches(record: LeaseRecord | None, holder: str, token: int, request_id: str) -> bool:
    return (
        record is not None
        and record.holder == holder
        and record.token == token
        and record.request_id == request_id
    )


def _freed(record: LeaseRecord, *, token: int) -> LeaseRecord:
    return replace(record, token=token, holder=None, request_id=None, acquired_at=None)
