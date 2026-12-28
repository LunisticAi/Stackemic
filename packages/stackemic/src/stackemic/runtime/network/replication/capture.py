"""Capture of local writes to replicated tables, in the writer's own transaction."""

from __future__ import annotations

import json
import re
import time
import weakref
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable, Iterator, Literal, Mapping

import sqlalchemy
from sqlalchemy import Engine, delete, event, func, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session as SqlSession
from sqlalchemy.orm import sessionmaker
from sqlalchemy.sql.dml import Delete, Insert, Update
from sqlalchemy.sql.elements import TextClause
from sqlalchemy.sql.selectable import TextualSelect

from stackemic.mesh import NotOwnerError, ReplicationWriteForbidden
from stackemic.mesh.certificates import canonical_bytes
from stackemic.mesh.hlc import Hlc, tick
from stackemic.mesh.schema import (
    CHANGES_TABLE,
    NETWORK_STATE_TABLE,
    REPLICA_COLUMNS_TABLE,
    REPLICA_ROWS_TABLE,
)
from stackemic.mesh.values import encode_value

from .plan import ReplicatedTable, ReplicationPlan
from .signing import sign_change

_FLUSHING: ContextVar[bool] = ContextVar("stackemic_replication_flushing", default=False)
_APPLYING: ContextVar[bool] = ContextVar("stackemic_replication_applying", default=False)
# The session whose flush ``before_flush`` let through, as a weak reference.
_FLUSH_SESSION: "ContextVar[weakref.ref[SqlSession] | None]" = ContextVar(
    "stackemic_replication_flush_session", default=None
)
_CAPTURES: "weakref.WeakKeyDictionary[Engine, _Capture]" = weakref.WeakKeyDictionary()

# A pull answer that carries one change also carries the envelope of the message and the
# certificate of the origin. This much of ``Network.max_message_bytes`` stays free for them, so
# every change that capture accepts fits in a pull answer on its own (see ``sync.serve_pull``).
ANSWER_RESERVE_BYTES = 16 * 1024

_WRITE_VERB = re.compile(r"\b(insert|update|delete|replace)\b", re.IGNORECASE)
_SQL_COMMENT = re.compile(r"/\*.*?\*/|--[^\n]*", re.DOTALL)

Operation = Literal["insert", "update", "delete"]

# Per root transaction, in ``Session.info``: the first sequence of the transaction and whether it
# is live, and whether it recorded a change.
_TXN_KEY = "_stackemic_txn"
_CHANGED_KEY = "_stackemic_txn_changed"


@contextmanager
def applying() -> Iterator[None]:
    """Mark the enclosed code as applying remote changes (capture and guards are off)."""

    token = _APPLYING.set(True)
    try:
        yield
    finally:
        _APPLYING.reset(token)


@contextmanager
def framework_write() -> Iterator[None]:
    """Allow Core statements on replicated framework tables inside the block."""

    token = _FLUSHING.set(True)
    try:
        yield
    finally:
        _FLUSHING.reset(token)


def is_applying() -> bool:
    return _APPLYING.get()


def _guards_off() -> bool:
    """Whether the running statement belongs to apply, a framework write, or an ORM flush.

    A flush counts only while ``Session.flush`` runs. A flush that stops before it writes (an
    error in ``before_flush``, or nothing to write) fires no event after ``before_flush``, so the
    session itself is asked; no guard stays open after it.
    """

    if _APPLYING.get() or _FLUSHING.get():
        return True
    reference = _FLUSH_SESSION.get()
    session = reference() if reference is not None else None
    return session is not None and bool(getattr(session, "_flushing", False))


class _Capture:
    def __init__(
        self,
        plan: ReplicationPlan,
        node_id: str,
        node_seed: bytes,
        max_message_bytes: int,
        on_commit: Callable[[], None] | None = None,
    ) -> None:
        self.plan = plan
        self._live = plan.live_tables
        self._on_commit = on_commit
        self.node_id = node_id
        self._node_seed = node_seed
        self._max_change_bytes = max_message_bytes - ANSWER_RESERVE_BYTES
        self.patterns = {
            name: re.compile(rf"\b{re.escape(name)}\b", re.IGNORECASE) for name in plan.tables
        }
        # Write statements that name a replicated table as their target; a schema prefix, quotes
        # and comments (removed first) do not hide it.
        self._target_patterns = {
            name: re.compile(
                r"\b(?:insert(?:\s+or\s+\w+)?\s+into|replace\s+into|update(?:\s+or\s+\w+)?"
                r"|delete\s+from)\s+(?:[\"`\[]?\w+[\"`\]]?\s*\.\s*)?[\"`\[]?"
                + re.escape(name)
                + r"[\"`\]]?(?!\w)",
                re.IGNORECASE,
            )
            for name in plan.tables
        }

    # ---- change recording ---------------------------------------------

    def record(
        self,
        session: SqlSession,
        *,
        entry: ReplicatedTable,
        primary_key: str,
        op: Operation,
        columns: Mapping[str, Any],
        tenant: str | None,
        clock: str | None = None,
    ) -> None:
        connection = session.connection()
        state = connection.execute(
            select(NETWORK_STATE_TABLE.c.hlc, NETWORK_STATE_TABLE.c.next_seq).where(
                NETWORK_STATE_TABLE.c.node_id == self.node_id
            )
        ).first()
        if state is None:
            raise RuntimeError("The node network schema has no state row for this node.")
        now = time.time()
        sequence = int(state[1])
        # A change recorded again keeps the clock of the value it carries: it must not win over a
        # newer value of another node, and the local clocks of the row already hold it.
        encoded = (
            clock if clock is not None else tick(Hlc.decode(state[0]), int(now * 1000)).encode()
        )
        stored = dumps_columns(columns)
        unsigned = {
            "origin_node": self.node_id,
            "origin_seq": sequence,
            "hlc": encoded,
            "tenant": tenant,
            "table_name": entry.name,
            "primary_key": primary_key,
            "op": op,
            "columns": json.loads(stored),
            "schema_fingerprint": entry.fingerprint,
        }
        signature = sign_change(self._node_seed, unsigned)
        size = len(canonical_bytes({**unsigned, "signature": signature}))
        if size > self._max_change_bytes:
            # No pull answer could carry it, so every peer would stop reading this log here.
            raise ReplicationWriteForbidden(
                f"the change of {entry.name} row {primary_key} has {size} bytes; a replicated "
                f"change may have at most {self._max_change_bytes} "
                "(network.max_message_bytes less the room of a pull answer)"
            )
        connection.execute(
            update(NETWORK_STATE_TABLE)
            .where(NETWORK_STATE_TABLE.c.node_id == self.node_id)
            .values(hlc=state[0] if clock is not None else encoded, next_seq=sequence + 1)
        )
        transaction = session.info.get(_TXN_KEY)
        if transaction is None:
            transaction = session.info[_TXN_KEY] = {"seq": sequence, "live": False}
        if entry.name in self._live and not transaction["live"]:
            # The transaction is live as a whole: its earlier rows move to the live lane in this
            # same open transaction, so no peer ever reads them in the bulk lane.
            transaction["live"] = True
            connection.execute(
                update(CHANGES_TABLE)
                .where(
                    CHANGES_TABLE.c.origin_node == self.node_id,
                    # The transaction starts at its first sequence: this range uses the
                    # (origin_node, origin_seq) index instead of a scan of the whole log.
                    CHANGES_TABLE.c.origin_seq >= transaction["seq"],
                    CHANGES_TABLE.c.txn_seq == transaction["seq"],
                )
                .values(lane="live")
            )
        session.info[_CHANGED_KEY] = True
        connection.execute(
            CHANGES_TABLE.insert().values(
                origin_node=self.node_id,
                origin_seq=sequence,
                hlc=encoded,
                tenant=tenant,
                table_name=entry.name,
                primary_key=primary_key,
                op=op,
                columns=stored,
                schema_fingerprint=entry.fingerprint,
                signature=signature,
                txn_seq=transaction["seq"],
                lane="live" if transaction["live"] else "bulk",
                received_at=now,
            )
        )
        if clock is not None:
            return
        deleted = op == "delete"
        # The row clock marks the latest life event (insert or delete); updates keep it.
        life = encoded if op != "update" else Hlc(0, 0, self.node_id).encode()
        meta = sqlite_insert(REPLICA_ROWS_TABLE).values(
            table_name=entry.name,
            primary_key=primary_key,
            owner_node=self.node_id,
            hlc=life,
            deleted=deleted,
        )
        connection.execute(
            meta.on_conflict_do_nothing(index_elements=["table_name", "primary_key"])
            if op == "update"
            else meta.on_conflict_do_update(
                index_elements=["table_name", "primary_key"],
                set_={
                    # An insert makes this node the owner of the new life of the row, also when a
                    # former owner deleted it. A delete leaves the owner as it is.
                    "owner_node": self.node_id
                    if op == "insert"
                    else func.coalesce(REPLICA_ROWS_TABLE.c.owner_node, self.node_id),
                    "hlc": encoded,
                    "deleted": deleted,
                },
            )
        )
        if deleted:
            # A deleted row keeps no column clocks: an insert that follows is a new life.
            connection.execute(
                delete(REPLICA_COLUMNS_TABLE).where(
                    REPLICA_COLUMNS_TABLE.c.table_name == entry.name,
                    REPLICA_COLUMNS_TABLE.c.primary_key == primary_key,
                )
            )
            return
        for column in columns:
            connection.execute(
                sqlite_insert(REPLICA_COLUMNS_TABLE)
                .values(
                    table_name=entry.name,
                    primary_key=primary_key,
                    column_name=column,
                    hlc=encoded,
                )
                .on_conflict_do_update(
                    index_elements=["table_name", "primary_key", "column_name"],
                    set_={"hlc": encoded},
                )
            )

    # ---- listeners -----------------------------------------------------

    def _entry_for(self, instance: Any) -> ReplicatedTable | None:
        """The plan entry of the table that ``instance`` is mapped to.

        The table name decides, not the class: every class mapped to a replicated table (a
        second import of a module, a class that a factory refresh rebuilt) is captured.
        """

        table = getattr(instance, "__table__", None)
        return self.plan.get(table.name) if table is not None else None

    def before_flush(self, session: SqlSession, flush_context: Any, instances: Any) -> None:
        if _APPLYING.get():
            return
        connection = None
        for instance in (*session.dirty, *session.deleted):
            entry = self._entry_for(instance)
            if entry is None or entry.policy != "owner":
                continue
            if instance in session.dirty and not session.is_modified(instance):
                continue
            connection = connection or session.connection()
            owner = connection.execute(
                select(REPLICA_ROWS_TABLE.c.owner_node).where(
                    REPLICA_ROWS_TABLE.c.table_name == entry.name,
                    REPLICA_ROWS_TABLE.c.primary_key == str(instance.id),
                )
            ).scalar_one_or_none()
            if owner is not None and owner != self.node_id:
                raise NotOwnerError(f"{entry.name} row {instance.id} is owned by another node")
        # Only now, when the flush may write, do its statements pass the guards.
        _FLUSH_SESSION.set(weakref.ref(session))

    def after_flush(self, session: SqlSession, flush_context: Any) -> None:
        if _APPLYING.get():
            return
        for instance in tuple(session.new):
            self._capture(session, instance, "insert")
        for instance in tuple(session.dirty):
            if session.is_modified(instance):
                self._capture(session, instance, "update")
        for instance in tuple(session.deleted):
            self._capture(session, instance, "delete")

    def _capture(self, session: SqlSession, instance: Any, op: Operation) -> None:
        entry = self._entry_for(instance)
        if entry is None:
            return
        state = sqlalchemy.inspect(instance)
        columns: dict[str, Any] = {}
        if op != "delete":
            refreshed: dict[str, Any] = {}
            changed: dict[str, Any] = {}
            for attribute in state.mapper.column_attrs:
                column = attribute.columns[0]
                if column.table.name != entry.name:
                    continue
                if op == "insert":
                    columns[column.name] = encode_value(getattr(instance, attribute.key))
                elif state.attrs[attribute.key].history.has_changes():
                    changed[column.name] = encode_value(getattr(instance, attribute.key))
                elif column.onupdate is not None:
                    # The flush set this column (for example updated_at): replicas keep that value.
                    refreshed[column.name] = encode_value(getattr(instance, attribute.key))
            if op == "update":
                if not changed:
                    return
                columns = {**refreshed, **changed}
        tenant = None
        if entry.tenant_column is not None:
            raw = getattr(instance, entry.tenant_column, None)
            tenant = None if raw is None else str(raw)
        self.record(
            session,
            entry=entry,
            primary_key=str(instance.id),
            op=op,
            columns=columns,
            tenant=tenant,
        )

    def committed(self, session: SqlSession) -> None:
        if session.info.get(_CHANGED_KEY) and self._on_commit is not None:
            self._on_commit()

    def release_transaction(self, session: SqlSession, transaction: Any) -> None:
        if transaction.parent is None:
            session.info.pop(_TXN_KEY, None)
            session.info.pop(_CHANGED_KEY, None)

    def release_flush(self, session: SqlSession, *_args: Any) -> None:
        reference = _FLUSH_SESSION.get()
        if reference is not None and reference() in (session, None):
            _FLUSH_SESSION.set(None)

    def guard(
        self, conn: Any, clauseelement: Any, multiparams: Any, params: Any, options: Any
    ) -> None:
        if _guards_off():
            return
        if isinstance(clauseelement, (Insert, Update, Delete)):
            name = getattr(getattr(clauseelement, "table", None), "name", None)
            if name in self.plan.tables:
                raise ReplicationWriteForbidden(
                    f"{name} is replicated; write it through ORM sessions"
                )
            return
        if isinstance(clauseelement, TextualSelect):
            clauseelement = clauseelement.element
        if isinstance(clauseelement, TextClause):
            text = clauseelement.text
            if _WRITE_VERB.search(text):
                for name, pattern in self.patterns.items():
                    if pattern.search(text):
                        raise ReplicationWriteForbidden(
                            f"raw SQL touching replicated table {name} is forbidden"
                        )

    def guard_cursor(
        self,
        connection: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        """Refuse write SQL on a replicated table at the SQLAlchemy cursor level.

        ``Connection.exec_driver_sql`` does not fire ``before_execute``, so this hook is the
        only place that sees it. A raw DBAPI cursor, another SQLite connection to the same file,
        and DDL are not guarded.
        """

        if not _WRITE_VERB.search(statement) or _guards_off():
            return
        sql = _SQL_COMMENT.sub(" ", statement)
        for name, pattern in self._target_patterns.items():
            if pattern.search(sql):
                raise ReplicationWriteForbidden(
                    f"raw SQL writes to replicated table {name!r} are forbidden; use the ORM"
                )


def dumps_columns(columns: Mapping[str, Any]) -> str:
    """The canonical JSON text of the encoded columns of a change."""

    return json.dumps(dict(columns), sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def install_capture(
    *,
    session_local: sessionmaker,
    engine: Engine,
    plan: ReplicationPlan,
    node_id: str,
    node_seed: bytes,
    max_message_bytes: int,
    on_commit: Callable[[], None] | None = None,
) -> None:
    """Register the capture listeners; ``node_seed`` signs every change this node records.

    A change larger than ``max_message_bytes`` less ``ANSWER_RESERVE_BYTES`` is refused.
    ``on_commit`` is called after each commit that recorded a change.
    """

    capture = _Capture(plan, node_id, node_seed, max_message_bytes, on_commit)
    _CAPTURES[engine] = capture
    event.listen(session_local, "before_flush", capture.before_flush)
    event.listen(session_local, "after_flush", capture.after_flush)
    event.listen(session_local, "after_flush_postexec", capture.release_flush)
    event.listen(session_local, "after_soft_rollback", capture.release_flush)
    event.listen(session_local, "after_commit", capture.committed)
    event.listen(session_local, "after_transaction_end", capture.release_transaction)
    event.listen(engine, "before_execute", capture.guard)
    event.listen(engine, "before_cursor_execute", capture.guard_cursor)


def _capture_for(session: SqlSession) -> _Capture:
    capture = _CAPTURES.get(session.get_bind().engine)
    if capture is None:
        raise RuntimeError("Replication capture is not installed for this database.")
    return capture


def record_local_change(
    session: SqlSession,
    *,
    table_name: str,
    primary_key: str,
    op: Operation,
    columns: Mapping[str, Any],
    tenant: str | None = None,
    clock: str | None = None,
) -> None:
    """Record one change of a replicated table outside an ORM flush.

    Framework tables (``model=None`` in the plan) record every write this way, and the owner
    audit (``audit``) records with it the owned rows that have no change record.

    ``clock`` records the change with that clock of this node and leaves the row clocks as they
    are: only for a value recorded again under the current plan (see ``resend``)."""

    capture = _capture_for(session)
    entry = capture.plan.get(table_name)
    if entry is None:
        raise ValueError(f"table {table_name!r} is not replicated")
    token = _FLUSHING.set(True)
    try:
        capture.record(
            session,
            entry=entry,
            primary_key=primary_key,
            op=op,
            columns=columns,
            tenant=tenant,
            clock=clock,
        )
    finally:
        _FLUSHING.reset(token)


def write_framework_row(
    session: SqlSession,
    table_name: str,
    values: Mapping[str, Any],
    *,
    tenant: str | None = None,
) -> None:
    """Insert one row of a replicated framework table and record its change."""

    capture = _capture_for(session)
    entry = capture.plan.get(table_name)
    if entry is None or entry.model is not None:
        raise ValueError(f"{table_name} is not a replicated framework table")
    with framework_write():
        session.execute(entry.table.insert().values(**values))
    record_local_change(
        session,
        table_name=table_name,
        primary_key=str(values["id"]),
        op="insert",
        columns={key: encode_value(value) for key, value in values.items()},
        tenant=tenant,
    )


def update_framework_row(
    session: SqlSession,
    table_name: str,
    primary_key: str,
    values: Mapping[str, Any],
    *,
    tenant: str | None = None,
) -> None:
    """Update one row of a replicated framework table and record its change."""

    capture = _capture_for(session)
    entry = capture.plan.get(table_name)
    if entry is None or entry.model is not None:
        raise ValueError(f"{table_name} is not a replicated framework table")
    with framework_write():
        session.execute(
            entry.table.update().where(entry.table.c.id == primary_key).values(**values)
        )
    record_local_change(
        session,
        table_name=table_name,
        primary_key=primary_key,
        op="update",
        columns={key: encode_value(value) for key, value in values.items()},
        tenant=tenant,
    )


def is_replicated_framework_table(session: SqlSession, table_name: str) -> bool:
    capture = _CAPTURES.get(session.get_bind().engine)
    entry = capture.plan.get(table_name) if capture is not None else None
    return entry is not None and entry.model is None


def delete_framework_row(
    session: SqlSession, table_name: str, primary_key: str, *, tenant: str | None = None
) -> None:
    """Delete one row of a replicated framework table and record its change."""

    capture = _capture_for(session)
    entry = capture.plan.get(table_name)
    if entry is None or entry.model is not None:
        raise ValueError(f"{table_name} is not a replicated framework table")
    with framework_write():
        session.execute(entry.table.delete().where(entry.table.c.id == primary_key))
    record_local_change(
        session,
        table_name=table_name,
        primary_key=primary_key,
        op="delete",
        columns={},
        tenant=tenant,
    )


__all__ = [
    "ANSWER_RESERVE_BYTES",
    "applying",
    "delete_framework_row",
    "dumps_columns",
    "framework_write",
    "install_capture",
    "is_applying",
    "is_replicated_framework_table",
    "record_local_change",
    "update_framework_row",
    "write_framework_row",
]
