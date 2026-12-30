"""
Session Proxy - Context-bound session access.

Provides a lightweight, context-aware proxy for per-request session usage.
Storage-agnostic - the session object can be any database session type.
"""

from __future__ import annotations

import contextlib
import contextvars
import inspect
import re
from functools import partial
from typing import Any, Iterator, Optional, cast

import anyio
from sqlalchemy import event
from sqlalchemy.exc import MissingGreenlet
from sqlalchemy.orm import Session as SqlAlchemySession
from sqlalchemy.orm import with_loader_criteria
from sqlalchemy.sql import util as sql_util
from sqlalchemy.sql import visitors
from sqlalchemy.sql.elements import ColumnClause, TextClause
from sqlalchemy.sql.selectable import AliasedReturnsRows, Exists, Select, TableClause
from sqlalchemy.sql.util import find_tables
from sqlalchemy.sql.visitors import HasTraverseInternals

from stackemic.core.identity.tenancy import (
    constrain_tenant_object,
    current_tenant,
    require_tenant_for,
    tenant_key_for,
)
from stackemic.core.models import orm as model_orm
from stackemic.databases.pool import (
    ServingLoopCheckoutRefused,
    ServingLoopQueuePool,
    on_serving_loop,
    run_off_serving_loop,
)

from .commit import current_managed_commit_controller

_CURRENT_SESSION: contextvars.ContextVar[Optional[Any]] = contextvars.ContextVar(
    "stackemic_session", default=None
)
_NESTED_ENDPOINT_DEPTH: contextvars.ContextVar[int] = contextvars.ContextVar(
    "stackemic_nested_endpoint_depth", default=0
)

_TENANT_GUARD_MARKER = "stackemic_tenant_guards"
# Count of ``Session.aget``, ``Session.aflush`` and ``Session.acommit`` calls that use the
# session in a worker thread now.
_WORKER_CALLS = "stackemic_worker_calls"
_TENANT_ASYNC_CONNECTION_GUARD = "_stackemic_tenant_connection_guard"
_FRAMEWORK_STATEMENT_OPTION = "stackemic_framework_statement"
_RAW_SQL_REFUSED = "raw SQL is forbidden in a trusted tenant context"
_BARE_TABLE_REFUSED = "tenant-scoped query must read an ORM entity, not a bare table"
# SQL text that can only name columns or numbers, with an optional direction: it holds no
# condition and no subquery, so it cannot widen what the tenant filter lets through.
_PLAIN_SQL_TERM = r'(?:\*|[\w."`]+(?:\s+(?:asc|desc))?(?:\s+nulls\s+(?:first|last))?)'
_PLAIN_SQL = re.compile(rf"\s*{_PLAIN_SQL_TERM}(?:\s*,\s*{_PLAIN_SQL_TERM})*\s*", re.IGNORECASE)


def framework_statement(statement: Any) -> Any:
    """Mark a Core statement on a table that Stackemic owns, such as the durable job table.

    The tenant guard refuses Core SQL in a tenant context. It runs a marked statement in the
    caller's transaction when the statement is a SQL construct, not text, and reads or writes no
    tenant-scoped table. Only framework code marks statements, for example the enqueue of the
    embedded-index sync job.
    """

    return statement.execution_options(**{_FRAMEWORK_STATEMENT_OPTION: True})


def _is_framework_statement(execute_state: Any) -> bool:
    if not execute_state.execution_options.get(_FRAMEWORK_STATEMENT_OPTION):
        return False
    statement = execute_state.statement
    if isinstance(statement, TextClause):
        return False
    touched = {
        getattr(table, "key", None)
        for table in find_tables(statement, include_aliases=True, include_joins=True)
    }
    target = getattr(statement, "table", None)
    if target is not None:
        touched.add(getattr(target, "key", None))
    tenant_tables = {
        getattr(model, "__table__").key
        for model in _tenant_models()
        if getattr(model, "__table__", None) is not None
    }
    return not (touched & tenant_tables)


def _guarded_sqlalchemy_session(value: Any) -> Any | None:
    try:
        candidate = object.__getattribute__(value, "sync_session")
    except AttributeError:
        candidate = value
    try:
        info = object.__getattribute__(candidate, "info")
    except AttributeError:
        return None
    return candidate if isinstance(info, dict) else None


def _tenant_models() -> tuple[type, ...]:
    # Every model class registers itself in ``_LIVE_MODEL_CLASSES``; each class owns
    # its own mapper registry, so the models are not reachable from one registry.
    # ``_MODEL_CLASSES`` is keyed by module and name, so a second class with the same
    # name would hide the first one.
    return tuple(
        model for model in tuple(model_orm._LIVE_MODEL_CLASSES) if tenant_key_for(model) is not None
    )


def _statement_touches_tenant_model(statement: Any) -> bool:
    # ORM-enabled DML targets an AnnotatedTable, so compare table keys, not identity.
    table_key = getattr(getattr(statement, "table", None), "key", None)
    return any(
        getattr(getattr(model, "__table__", None), "key", None) == table_key
        for model in _tenant_models()
    )


def _core_subquery_touches_tenant_model(statement: Any) -> bool:
    # Loader criteria filters ORM entity queries only. A nested SELECT or EXISTS
    # built without an ORM entity (for example ``exists().where(Model.x == ...)``)
    # reads a tenant table that no criteria reaches.
    tenant_tables = {
        getattr(model, "__table__").key
        for model in _tenant_models()
        if getattr(model, "__table__", None) is not None
    }
    for node in visitors.iterate(statement):
        if node is statement or not isinstance(node, (Select, Exists)):
            continue
        attrs = getattr(node, "_propagate_attrs", None) or {}
        if attrs.get("compile_state_plugin") == "orm":
            continue
        if any(
            getattr(table, "key", None) in tenant_tables
            for table in find_tables(node, include_aliases=True)
        ):
            return True
    return False


def _is_plain_sql(fragment: str) -> bool:
    return _PLAIN_SQL.fullmatch(fragment) is not None


def _refuse_unfiltered_reads(statement: Any) -> None:
    """Refuse the parts of an ORM statement that loader criteria cannot filter by tenant.

    SQL text is one: ``from_statement(text(...))`` drops the filter, and ``filter(text("a OR b"))``
    leaves ``a`` without it. A tenant table that is not read through its model is the other.
    SQLAlchemy marks what belongs to a model with the ``parententity`` annotation. A plain column of
    the table is filtered only when the same SELECT also reads the model.
    """

    tenant_tables = {
        getattr(model, "__table__").fullname
        for model in _tenant_models()
        if getattr(model, "__table__", None) is not None
    }
    modelled: set[tuple[int, str]] = set()
    plain: set[tuple[int, str]] = set()
    seen: set[tuple[int, int]] = set()
    pending: list[tuple[Any, int, bool]] = [(statement, id(statement), False)]
    while pending:
        node, scope, aliased = pending.pop()
        if (id(node), scope) in seen:
            continue
        seen.add((id(node), scope))
        if isinstance(node, TextClause) and not _is_plain_sql(node.text):
            raise PermissionError(_RAW_SQL_REFUSED)
        if isinstance(node, ColumnClause):
            if node.is_literal and not _is_plain_sql(str(node.name)):
                raise PermissionError(_RAW_SQL_REFUSED)
            source = node.table
        else:
            source = node
        of_model = "parententity" in getattr(node, "_annotations", {})
        if isinstance(source, TableClause):
            if of_model:
                modelled.add((scope, source.fullname))
            elif source.fullname in tenant_tables:
                if aliased:
                    raise PermissionError(_BARE_TABLE_REFUSED)
                plain.add((scope, source.fullname))
            continue
        if of_model and isinstance(getattr(source, "element", None), TableClause):
            continue  # an alias of a model is filtered like the model
        if source is not node:
            if source is not None:
                pending.append((source, scope, False))
            continue
        if isinstance(node, Select):
            scope = id(node)
        # ``Select.get_children`` also lists the plain table behind each model column, so ask the
        # base class for the parts that the statement names.
        children = HasTraverseInternals.get_children(
            cast(Any, node), omit_attrs=("_correlate", "_correlate_except")
        )
        inside_alias = isinstance(node, AliasedReturnsRows)
        pending.extend((child, scope, inside_alias) for child in children)
    if plain - modelled:
        raise PermissionError(_BARE_TABLE_REFUSED)


def _tenant_orm_execute(execute_state: Any) -> None:
    tenant = current_tenant()
    if tenant is None:
        if execute_state.is_orm_statement:
            touched = {
                table.name
                for table in sql_util.find_tables(
                    execute_state.statement, include_aliases=True, include_joins=True
                )
                if hasattr(table, "name")
            }
            for model in _tenant_models():
                if getattr(model, "__table__").name in touched:
                    raise RuntimeError(f"{model.__name__} requires a trusted tenant context")
        return
    if not execute_state.is_orm_statement:
        if _is_framework_statement(execute_state):
            return
        raise PermissionError(_RAW_SQL_REFUSED)
    if _core_subquery_touches_tenant_model(execute_state.statement):
        raise PermissionError(
            "tenant-scoped subquery must query an ORM entity, not a bare table or EXISTS"
        )
    _refuse_unfiltered_reads(execute_state.statement)
    if execute_state.is_insert and _statement_touches_tenant_model(execute_state.statement):
        raise PermissionError("tenant-scoped INSERT statement is forbidden; use Session.add_all()")
    if not (execute_state.is_select or execute_state.is_delete or execute_state.is_update):
        return
    if execute_state.is_update and _statement_touches_tenant_model(execute_state.statement):
        raise PermissionError("tenant-scoped bulk UPDATE is forbidden; update scoped ORM rows")
    options = [
        with_loader_criteria(
            model,
            getattr(model, cast(str, tenant_key_for(model))) == tenant,
            include_aliases=True,
        )
        for model in _tenant_models()
    ]
    execute_state.statement = execute_state.statement.options(*options)


def _tenant_before_flush(session: Any, *_args: Any) -> None:
    for value in tuple(session.new) + tuple(session.dirty):
        constrain_tenant_object(value)
    for value in tuple(session.deleted):
        constraint = require_tenant_for(type(value))
        if constraint is not None:
            key, tenant = constraint
            if str(getattr(value, key, "")) != tenant:
                raise PermissionError(f"Cross-tenant delete is forbidden for {key}")


def _install_tenant_guards(value: Any) -> None:
    session = _guarded_sqlalchemy_session(value)
    if session is None:
        return
    _install_tenant_async_connection_guard(value, session)
    if session.info.get(_TENANT_GUARD_MARKER):
        return
    event.listen(session, "do_orm_execute", _tenant_orm_execute)
    event.listen(session, "before_flush", _tenant_before_flush)
    _install_tenant_bulk_guards(session)
    session.info[_TENANT_GUARD_MARKER] = True


def _install_tenant_async_connection_guard(value: Any, sync_session: Any) -> None:
    if value is sync_session or getattr(value, _TENANT_ASYNC_CONNECTION_GUARD, False):
        return
    original_connection = getattr(value, "connection", None)
    if not callable(original_connection):
        return

    async def guarded_connection(*args: Any, **kwargs: Any) -> Any:
        if current_tenant() is not None:
            raise PermissionError(
                "Direct SQLAlchemy connection access is forbidden in tenant context"
            )
        result = original_connection(*args, **kwargs)
        return await result if inspect.isawaitable(result) else result

    value.connection = guarded_connection
    setattr(value, _TENANT_ASYNC_CONNECTION_GUARD, True)


def _install_tenant_bulk_guards(session: Any) -> None:
    original_insert = session.bulk_insert_mappings
    original_update = session.bulk_update_mappings
    original_save = session.bulk_save_objects
    original_connection = session.connection

    def mapped_class(mapper: Any) -> Any:
        return getattr(mapper, "class_", mapper)

    def guarded_insert(mapper: Any, mappings: Any, *args: Any, **kwargs: Any) -> Any:
        constraint = require_tenant_for(mapped_class(mapper))
        if constraint is None:
            return original_insert(mapper, mappings, *args, **kwargs)
        key, tenant = constraint
        constrained = []
        for mapping in mappings:
            row = dict(mapping)
            supplied = row.get(key)
            if supplied is not None and str(supplied) != tenant:
                raise PermissionError(f"Client tenant override is forbidden for {key}")
            row[key] = tenant
            constrained.append(row)
        return original_insert(mapper, constrained, *args, **kwargs)

    def guarded_update(mapper: Any, mappings: Any, *args: Any, **kwargs: Any) -> Any:
        if require_tenant_for(mapped_class(mapper)) is not None:
            raise PermissionError(
                "tenant-scoped bulk_update_mappings is forbidden; use scoped ORM rows"
            )
        return original_update(mapper, mappings, *args, **kwargs)

    def guarded_save(objects: Any, *args: Any, **kwargs: Any) -> Any:
        materialized = list(objects)
        if any(require_tenant_for(type(value)) is not None for value in materialized):
            raise PermissionError(
                "tenant-scoped bulk_save_objects is forbidden; use Session.add_all()"
            )
        return original_save(materialized, *args, **kwargs)

    def guarded_connection(*args: Any, **kwargs: Any) -> Any:
        if current_tenant() is not None:
            raise PermissionError(
                "Direct SQLAlchemy connection access is forbidden in tenant context"
            )
        return original_connection(*args, **kwargs)

    session.bulk_insert_mappings = guarded_insert
    session.bulk_update_mappings = guarded_update
    session.bulk_save_objects = guarded_save
    session.connection = guarded_connection


def _evict_foreign_tenant_objects(value: Any) -> None:
    session = _guarded_sqlalchemy_session(value)
    if session is None:
        return
    for instance in tuple(session.identity_map.values()):
        constraint = require_tenant_for(type(instance))
        if constraint is None:
            continue
        key, tenant = constraint
        if str(getattr(instance, key, "")) != tenant:
            session.expunge(instance)


@contextlib.contextmanager
def nested_endpoint_call() -> Iterator[None]:
    """Mark a same-process endpoint call as nested under the active root use case."""
    token = _NESTED_ENDPOINT_DEPTH.set(_NESTED_ENDPOINT_DEPTH.get() + 1)
    try:
        yield
    finally:
        _NESTED_ENDPOINT_DEPTH.reset(token)


@contextlib.contextmanager
def root_endpoint_call() -> Iterator[None]:
    """Start a root use case: its calls are not nested under any earlier caller."""
    token = _NESTED_ENDPOINT_DEPTH.set(0)
    try:
        yield
    finally:
        _NESTED_ENDPOINT_DEPTH.reset(token)


def in_nested_endpoint_call() -> bool:
    return _NESTED_ENDPOINT_DEPTH.get() > 0


def managed_session_commit(target: Any, *, nested: bool | None = None) -> Any:
    """Commit through the active execution scope, or directly when unmanaged."""
    controller = current_managed_commit_controller()
    if controller is None or controller.db is not target:
        return target.commit()
    return controller.commit_explicitly(
        nested=in_nested_endpoint_call() if nested is None else bool(nested)
    )


def _holds_write_transaction(session: SqlAlchemySession) -> bool:
    if not session.in_transaction():
        return False
    connections = getattr(session.get_transaction(), "_connections", None)
    if connections is not None and not connections:
        # The transaction has no connection yet, so it holds no lock. Asking for its
        # connection would check one out of the pool.
        return False
    try:
        connection = SqlAlchemySession.connection(session)
    except MissingGreenlet:
        # An async session whose transaction has no connection yet holds no lock.
        return False
    return bool(getattr(connection.connection.driver_connection, "in_transaction", False))


@contextlib.contextmanager
def _worker_call(info: dict[Any, Any]) -> Iterator[None]:
    """Count a call that uses the session in a worker thread, so that
    :func:`end_read_transaction` keeps its transaction meanwhile."""

    info[_WORKER_CALLS] = info.get(_WORKER_CALLS, 0) + 1
    try:
        yield
    finally:
        remaining = info[_WORKER_CALLS] - 1
        if remaining:
            info[_WORKER_CALLS] = remaining
        else:
            del info[_WORKER_CALLS]


async def _run_session_call(target: Any, call: Any) -> Any:
    if isinstance(target, SqlAlchemySession) and on_serving_loop():
        with _worker_call(target.info):
            return await run_off_serving_loop(call)
    return await run_off_serving_loop(call)


def end_read_transaction(target: Any, *, expire: bool) -> bool:
    """End the read-only transaction of ``target``, so that its pooled connection goes back to
    the pool before a long wait.

    With ``expire``, the transaction rolls back: the objects that it loaded are expired and load
    again when they are read. Without ``expire``, the transaction commits. It has nothing to
    write, and the loaded objects keep their state unless the session expires them on commit.
    A session with uncommitted changes, a pending write, a savepoint, or a ``Session.aget`` read
    in a worker thread keeps its transaction. Returns whether a transaction ended.
    """

    if target is None:
        return False
    session = _guarded_sqlalchemy_session(target)
    if not isinstance(session, SqlAlchemySession) or not session.in_transaction():
        return False
    if session.info.get(_WORKER_CALLS):
        return False
    if (
        session.in_nested_transaction()
        or session.new
        or session.dirty
        or session.deleted
        or _holds_write_transaction(session)
    ):
        return False
    if expire:
        session.rollback()
    else:
        SqlAlchemySession.commit(session)
    return True


class _SessionProxy:
    """
    Lightweight, context-aware Session proxy.

    - Session.bind(obj): set the current backing session
    - Session.use(obj): context manager to bind for a scope
    - Session.get(): return current session or None
    - Session.clear(): remove current binding

    Any attribute access is forwarded to the bound object.
    """

    def bind(self, obj: Any) -> None:
        """Bind a session object to the current context."""
        _install_tenant_guards(obj)
        _evict_foreign_tenant_objects(obj)
        _CURRENT_SESSION.set(obj)

    def require_bound(self) -> Any:
        """
        Return the currently bound session or raise if none is bound.
        Useful for early validation in code paths that require a session.
        """
        sess = _CURRENT_SESSION.get()
        if sess is None:
            raise RuntimeError(
                "No Session bound. Ensure your adapter binds a session or use Session.use(db)."
            )
        return sess

    def holds_write_transaction(self) -> bool:
        """Whether the bound session holds an open database write transaction.

        SQLite has one writer. Another connection that writes while this session holds its
        write transaction waits for the busy timeout and then fails. The check runs no SQL:
        it reads the transaction state of the driver connection that the open transaction
        already uses. It calls the class method ``connection``, because a tenant guard
        replaces the instance attribute, and it calls it only inside an open transaction.
        """

        target = _CURRENT_SESSION.get()
        if target is None:
            return False
        session = _guarded_sqlalchemy_session(target)
        if not isinstance(session, SqlAlchemySession):
            return False
        return _holds_write_transaction(session)

    def release_read_transaction(self) -> bool:
        """End the read-only transaction of the bound session, so that its pooled connection goes
        back to the pool before a long wait, such as a call to another node.

        Objects that the transaction loaded are expired and load again when they are read. A
        session with uncommitted changes, a pending write, a savepoint, or a ``Session.aget``
        read in a worker thread keeps its transaction. Returns whether a transaction ended.
        """

        return end_read_transaction(_CURRENT_SESSION.get(), expire=True)

    async def aget(self, *args: Any, **kwargs: Any) -> Optional[Any]:
        """Load one row by identity, as ``Session.get(Model, identity)``, without blocking an
        event loop that serves requests.

        With a synchronous SQLAlchemy session on a serving event loop, a checkout must never
        wait. A ``ServingLoopQueuePool`` refuses at once when it is full: the read runs on the
        loop, and only a refused read moves to a worker thread, where it waits for the pool
        timeout. With another pool, the read runs in a worker thread. The connection stays with
        the transaction of the session, so the later reads of that transaction take no new
        checkout. On any other thread, the read runs directly: nothing else waits on that thread.
        Another session type reads on the event loop, and an awaitable result is awaited.
        """

        if not args and not kwargs:
            raise TypeError("Session.aget() takes the model and the identity to load")
        target = _CURRENT_SESSION.get()
        if not isinstance(target, SqlAlchemySession):
            value = self.get(*args, **kwargs)
            return await value if inspect.isawaitable(value) else value
        if not on_serving_loop():
            return self.get(*args, **kwargs)
        if isinstance(getattr(target.bind, "pool", None), ServingLoopQueuePool):
            try:
                return self.get(*args, **kwargs)
            except ServingLoopCheckoutRefused:
                pass  # The pool is full: wait for a connection in a worker thread.
        with _worker_call(target.info):
            return await anyio.to_thread.run_sync(partial(self.get, *args, **kwargs))

    async def aflush(self) -> None:
        """Flush the pending changes of the bound session, as ``Session.flush()``, without
        blocking an event loop that serves requests.

        A flush writes, so it can wait for the SQLite write lock. On a serving event loop, a
        synchronous session flushes in a worker thread: the wait lasts up to
        ``busy_timeout_seconds`` and the loop keeps serving. On any other thread, the flush runs
        directly. An async session's flush is awaited.
        """

        target = self.require_bound()
        flush = getattr(target, "flush", None)
        if not callable(flush):
            raise AttributeError("Bound session object has no callable flush() method.")
        await _run_session_call(target, flush)

    async def acommit(self) -> None:
        """Commit as ``Session.commit()``, without blocking an event loop that serves requests.

        Inside an endpoint or a durable job, the commit follows the same ownership rules as
        ``Session.commit()``: a root endpoint call commits, and a nested call or a job boundary
        only flushes. Commit callbacks are awaited on the loop. On a serving event loop, the
        flush or commit of a synchronous session runs in a worker thread, where the wait for the
        SQLite write lock lasts up to ``busy_timeout_seconds``.
        """

        target = self.require_bound()
        controller = current_managed_commit_controller()
        if controller is not None and controller.db is target:
            await controller.commit_explicitly_async(nested=in_nested_endpoint_call())
            return
        commit = getattr(target, "commit", None)
        if not callable(commit):
            raise AttributeError("Bound session object has no callable commit() method.")
        await _run_session_call(target, commit)

    @contextlib.contextmanager
    def use(self, obj: Any) -> Iterator[None]:
        """Context manager to bind a session for a scope."""
        _install_tenant_guards(obj)
        _evict_foreign_tenant_objects(obj)
        token = _CURRENT_SESSION.set(obj)
        try:
            yield
        finally:
            try:
                _CURRENT_SESSION.reset(token)
            except Exception:
                # Fallback across thread/context boundaries
                _CURRENT_SESSION.set(None)

    def get(self, *args: Any, **kwargs: Any) -> Optional[Any]:
        """
        Dual-mode getter:

        - `Session.get()` returns the currently bound session object (or None).
        - `Session.get(*args, **kwargs)` delegates to the bound session's
          own `get(...)` method (e.g. SQLAlchemy `Session.get(Model, id)`).
        """
        target = _CURRENT_SESSION.get()
        if not args and not kwargs:
            return target

        if target is None:
            raise RuntimeError(
                "No Session bound. Use router adapter or Session.bind/use() to provide one."
            )

        method = getattr(target, "get", None)
        if not callable(method):
            raise AttributeError("Bound session object has no callable get() method.")
        model: Any = args[0] if args else None
        constraint = require_tenant_for(model)
        if constraint is not None:
            if _guarded_sqlalchemy_session(target) is None:
                raise RuntimeError(
                    "Tenant-scoped Session.get() requires a guarded SQLAlchemy session"
                )
            _evict_foreign_tenant_objects(target)
        return method(*args, **kwargs)

    def query(self, *entities: Any, **kwargs: Any) -> Any:
        target = self.require_bound()
        method = getattr(target, "query", None)
        if not callable(method):
            raise AttributeError("Bound session object has no callable query() method.")
        for entity in entities:
            require_tenant_for(
                entity
            )  # fails closed without a tenant; the filter is applied at execute
        return method(*entities, **kwargs)

    def add(self, value: Any, *args: Any, **kwargs: Any) -> Any:
        constrain_tenant_object(value)
        return self.require_bound().add(value, *args, **kwargs)

    def add_all(self, values: Any, *args: Any, **kwargs: Any) -> Any:
        materialized = list(values)
        for value in materialized:
            constrain_tenant_object(value)
        return self.require_bound().add_all(materialized, *args, **kwargs)

    def delete(self, value: Any, *args: Any, **kwargs: Any) -> Any:
        constraint = require_tenant_for(type(value))
        if constraint is not None:
            key, tenant = constraint
            if str(getattr(value, key, "")) != tenant:
                raise PermissionError(f"Cross-tenant delete is forbidden for {key}")
        return self.require_bound().delete(value, *args, **kwargs)

    def clear(self) -> None:
        """Remove current binding."""
        _CURRENT_SESSION.set(None)

    def enforce_tenant(self) -> None:
        """Apply current trusted tenant identity to an already-bound session."""
        target = self.require_bound()
        _install_tenant_guards(target)
        _evict_foreign_tenant_objects(target)

    def __getattr__(self, name: str) -> Any:
        """Forward attribute access to the bound session."""
        target = _CURRENT_SESSION.get()
        if target is None:
            raise RuntimeError(
                "No Session bound. Use router adapter or Session.bind/use() to provide one."
            )
        if name == "commit":
            return lambda: managed_session_commit(target)
        return getattr(target, name)


Session = _SessionProxy()
