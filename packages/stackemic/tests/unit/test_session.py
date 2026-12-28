"""Exhaustive tests for stackemic.Session proxy.

Covers:
- A1: Basic lifecycle (bind, get, use, clear, getattr forwarding, nested use)
- A2: Error propagation & restoration
- A3: Reentrancy / recursion
- A4: Explicit bind vs use
- A5: Thread isolation (sync)
- A6: Task isolation (async)
- A7: Session proxy forwarding
- F:  Performance sanity (100 rapid calls)
"""

from __future__ import annotations

import asyncio
import sys
import threading
from typing import Any
from unittest.mock import MagicMock

import pytest
from stackemic.core.session.proxy import _CURRENT_SESSION, Session

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class FakeSession:
    """Minimal fake session for testing proxy forwarding."""

    def __init__(self, name: str = "default"):
        self.name = name
        self._items: list[Any] = []

    def add(self, item: Any) -> None:
        self._items.append(item)

    def query(self, model: Any) -> str:
        return f"query:{model}"

    def commit(self) -> None:
        pass


# ---------------------------------------------------------------------------
# A1: Basic lifecycle
# ---------------------------------------------------------------------------


class TestBasicLifecycle:
    """Session proxy basic operations."""

    def setup_method(self):
        Session.clear()

    def teardown_method(self):
        Session.clear()

    def test_initial_state_is_none(self):
        assert Session.get() is None

    def test_bind_and_get(self):
        db = FakeSession()
        Session.bind(db)
        assert Session.get() is db

    def test_clear(self):
        Session.bind(FakeSession())
        Session.clear()
        assert Session.get() is None

    def test_use_context_manager(self):
        db = FakeSession("scoped")
        with Session.use(db):
            assert Session.get() is db
            assert Session.get().name == "scoped"
        assert Session.get() is None

    def test_nested_use(self):
        outer = FakeSession("outer")
        inner = FakeSession("inner")

        with Session.use(outer):
            assert Session.get() is outer
            with Session.use(inner):
                assert Session.get() is inner
            assert Session.get() is outer
        assert Session.get() is None

    def test_getattr_forwarding(self):
        db = FakeSession()
        Session.bind(db)
        result = Session.query("User")
        assert result == "query:User"

    def test_getattr_add(self):
        db = FakeSession()
        Session.bind(db)
        Session.add({"id": 1})
        assert db._items == [{"id": 1}]

    def test_getattr_raises_when_unbound(self):
        with pytest.raises(RuntimeError, match="No Session bound"):
            Session.query("User")

    def test_require_bound_returns_session(self):
        db = FakeSession()
        Session.bind(db)
        assert Session.require_bound() is db

    def test_require_bound_raises_when_unbound(self):
        with pytest.raises(RuntimeError, match="No Session bound"):
            Session.require_bound()


# ---------------------------------------------------------------------------
# A2: Error propagation & restoration
# ---------------------------------------------------------------------------


class TestErrorPropagation:
    """Session.use restores state after exceptions."""

    def setup_method(self):
        Session.clear()

    def teardown_method(self):
        Session.clear()

    def test_exception_inside_use_restores_outer(self):
        outer = FakeSession("outer")
        inner = FakeSession("inner")

        with Session.use(outer):
            try:
                with Session.use(inner):
                    assert Session.get() is inner
                    raise ValueError("boom")
            except ValueError:
                pass
            # Outer session restored after inner raises
            assert Session.get() is outer

    def test_exception_inside_use_clears_if_no_outer(self):
        db = FakeSession()
        try:
            with Session.use(db):
                assert Session.get() is db
                raise ValueError("boom")
        except ValueError:
            pass
        # No outer session → back to None
        assert Session.get() is None

    def test_exception_does_not_leak_inner_session(self):
        """Verify inner session never leaks to outer scope."""
        inner = FakeSession("inner")
        try:
            with Session.use(inner):
                raise RuntimeError("fail")
        except RuntimeError:
            pass
        assert Session.get() is None

    def test_deeply_nested_exception_restoration(self):
        """Three levels: exception at deepest restores all the way."""
        s1 = FakeSession("s1")
        s2 = FakeSession("s2")
        s3 = FakeSession("s3")

        with Session.use(s1):
            with Session.use(s2):
                try:
                    with Session.use(s3):
                        assert Session.get() is s3
                        raise ValueError("deep")
                except ValueError:
                    pass
                assert Session.get() is s2
            assert Session.get() is s1
        assert Session.get() is None


# ---------------------------------------------------------------------------
# A3: Reentrancy / recursion
# ---------------------------------------------------------------------------


class TestReentrancy:
    """Session.use supports recursive/reentrant usage."""

    def setup_method(self):
        Session.clear()

    def teardown_method(self):
        Session.clear()

    def test_recursive_use(self):
        results = []

        def recurse(depth: int, db: FakeSession):
            with Session.use(db):
                results.append((depth, Session.get().name))
                if depth > 0:
                    recurse(depth - 1, FakeSession(f"level-{depth - 1}"))
                # After recursion returns, our session is restored
                results.append((depth, Session.get().name))

        recurse(3, FakeSession("level-3"))

        assert results == [
            (3, "level-3"),
            (2, "level-2"),
            (1, "level-1"),
            (0, "level-0"),
            (0, "level-0"),
            (1, "level-1"),
            (2, "level-2"),
            (3, "level-3"),
        ]
        assert Session.get() is None


# ---------------------------------------------------------------------------
# A4: Explicit bind vs use
# ---------------------------------------------------------------------------


class TestBindVsUse:
    """Session.bind is sticky; Session.use restores previous."""

    def setup_method(self):
        Session.clear()

    def teardown_method(self):
        Session.clear()

    def test_bind_overrides_current(self):
        db1 = FakeSession("first")
        db2 = FakeSession("second")
        Session.bind(db1)
        Session.bind(db2)
        assert Session.get() is db2

    def test_use_restores_after_bind(self):
        outer = FakeSession("outer")
        inner = FakeSession("inner")
        Session.bind(outer)
        with Session.use(inner):
            assert Session.get() is inner
        # use() restores outer even though it was set via bind
        assert Session.get() is outer

    def test_bind_inside_use_persists_until_exit(self):
        outer = FakeSession("outer")
        override = FakeSession("override")
        with Session.use(outer):
            Session.bind(override)
            assert Session.get() is override
        # use() exit resets to what was there before use()
        assert Session.get() is None


# ---------------------------------------------------------------------------
# A5: Thread isolation (sync)
# ---------------------------------------------------------------------------


class TestThreadIsolation:
    """ContextVar provides per-thread isolation."""

    def setup_method(self):
        Session.clear()

    def teardown_method(self):
        Session.clear()

    def test_two_threads_isolated(self):
        barrier = threading.Barrier(2)
        results: dict[str, Any] = {}

        def worker(name: str, db: FakeSession):
            with Session.use(db):
                barrier.wait(timeout=5)  # Both threads active simultaneously
                results[name] = Session.get().name
                barrier.wait(timeout=5)  # Both verify before exiting

        t1 = threading.Thread(target=worker, args=("t1", FakeSession("db-1")))
        t2 = threading.Thread(target=worker, args=("t2", FakeSession("db-2")))
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)

        assert results["t1"] == "db-1"
        assert results["t2"] == "db-2"

    def test_main_thread_unaffected_by_child(self):
        main_db = FakeSession("main")
        Session.bind(main_db)

        child_saw = {}

        def child():
            # A free-threaded interpreter copies the context of the parent into the thread.
            child_saw["before"] = Session.get()
            Session.bind(FakeSession("child"))
            child_saw["during"] = Session.get().name

        t = threading.Thread(target=child)
        t.start()
        t.join(timeout=5)

        # Main thread session untouched
        assert Session.get() is main_db
        inherits = getattr(sys.flags, "thread_inherit_context", 0) == 1
        assert child_saw["before"] is (main_db if inherits else None)
        assert child_saw["during"] == "child"


# ---------------------------------------------------------------------------
# A6: Task isolation (async)
# ---------------------------------------------------------------------------


class TestAsyncTaskIsolation:
    """ContextVar provides per-task isolation in asyncio."""

    def setup_method(self):
        Session.clear()

    def teardown_method(self):
        Session.clear()

    @pytest.mark.asyncio
    async def test_two_tasks_isolated(self):
        started = asyncio.Event()
        results: dict[str, Any] = {}

        async def task(name: str, db: FakeSession, peer_event: asyncio.Event):
            with Session.use(db):
                peer_event.set()
                await started.wait()  # Both tasks active simultaneously
                results[name] = Session.get().name

        e1 = asyncio.Event()
        e2 = asyncio.Event()

        t1 = asyncio.create_task(task("t1", FakeSession("async-1"), e1))
        t2 = asyncio.create_task(task("t2", FakeSession("async-2"), e2))

        await e1.wait()
        await e2.wait()
        started.set()

        await t1
        await t2

        assert results["t1"] == "async-1"
        assert results["t2"] == "async-2"

    @pytest.mark.asyncio
    async def test_task_does_not_leak_to_parent(self):
        parent_db = FakeSession("parent")
        Session.bind(parent_db)

        child_saw = {}

        async def child():
            child_saw["inherited"] = Session.get() is not None
            with Session.use(FakeSession("child")):
                child_saw["during"] = Session.get().name
            child_saw["after"] = Session.get()

        await asyncio.create_task(child())

        # Parent session untouched (asyncio tasks copy context)
        assert Session.get() is parent_db

    @pytest.mark.asyncio
    async def test_concurrent_use_no_leakage(self):
        """Many concurrent tasks each see only their own session."""
        results: dict[int, str] = {}
        count = 20
        ready = asyncio.Event()
        ready_count = {"n": 0}
        lock = asyncio.Lock()

        async def worker(idx: int):
            db = FakeSession(f"worker-{idx}")
            with Session.use(db):
                async with lock:
                    ready_count["n"] += 1
                    if ready_count["n"] == count:
                        ready.set()
                await ready.wait()  # All workers active at once
                results[idx] = Session.get().name

        await asyncio.gather(*(worker(i) for i in range(count)))

        for i in range(count):
            assert results[i] == f"worker-{i}"


# ---------------------------------------------------------------------------
# A7: Session proxy forwarding
# ---------------------------------------------------------------------------


class TestProxyForwarding:
    """All common session methods are properly forwarded."""

    def setup_method(self):
        Session.clear()

    def teardown_method(self):
        Session.clear()

    def test_forwards_arbitrary_methods(self):
        mock = MagicMock()
        Session.bind(mock)
        Session.execute("SELECT 1")
        mock.execute.assert_called_once_with("SELECT 1")

    def test_forwards_from_statement(self):
        mock = MagicMock()
        Session.bind(mock)
        Session.from_statement("SELECT 1")
        mock.from_statement.assert_called_once_with("SELECT 1")

    def test_forwards_properties(self):
        mock = MagicMock()
        mock.is_active = True
        Session.bind(mock)
        assert Session.is_active is True

    def test_attribute_error_on_missing(self):
        mock = MagicMock(spec=[])  # Empty spec - no attributes
        Session.bind(mock)
        with pytest.raises(AttributeError):
            Session.nonexistent_method()

    def test_commit_forwarded(self):
        mock = MagicMock()
        Session.bind(mock)
        Session.commit()
        mock.commit.assert_called_once()

    def test_rollback_forwarded(self):
        mock = MagicMock()
        Session.bind(mock)
        Session.rollback()
        mock.rollback.assert_called_once()

    def test_close_forwarded(self):
        mock = MagicMock()
        Session.bind(mock)
        Session.close()
        mock.close.assert_called_once()

    def test_get_with_args_forwarded(self):
        mock = MagicMock()
        mock.get.return_value = {"id": "abc"}
        Session.bind(mock)
        result = Session.get("Model", "abc")
        mock.get.assert_called_once_with("Model", "abc")
        assert result == {"id": "abc"}

    def test_get_with_args_requires_bound_session(self):
        Session.clear()
        with pytest.raises(RuntimeError, match="No Session bound"):
            Session.get("Model", "abc")


# ---------------------------------------------------------------------------
# F: Performance sanity
# ---------------------------------------------------------------------------


class TestPerformanceSanity:
    """Rapid session cycling should not leak or error."""

    def setup_method(self):
        Session.clear()

    def teardown_method(self):
        Session.clear()

    def test_100_rapid_use_cycles(self):
        for i in range(100):
            db = FakeSession(f"cycle-{i}")
            with Session.use(db):
                assert Session.get() is db
        assert Session.get() is None

    def test_100_nested_contexts(self):
        """Deeply nested use() calls all restore correctly."""
        sessions = [FakeSession(f"depth-{i}") for i in range(100)]
        tokens = []

        # Build nested contexts manually
        for s in sessions:
            token = _CURRENT_SESSION.set(s)
            tokens.append(token)

        # Verify deepest is active
        assert _CURRENT_SESSION.get() is sessions[-1]

        # Unwind
        for token in reversed(tokens):
            _CURRENT_SESSION.reset(token)

        assert _CURRENT_SESSION.get() is None

    @pytest.mark.asyncio
    async def test_100_concurrent_tasks(self):
        """100 concurrent async tasks with isolated sessions."""
        results: dict[int, str] = {}

        async def worker(idx: int):
            db = FakeSession(f"task-{idx}")
            with Session.use(db):
                await asyncio.sleep(0)  # Yield control
                results[idx] = Session.get().name

        await asyncio.gather(*(worker(i) for i in range(100)))

        for i in range(100):
            assert results[i] == f"task-{i}"


# ---------------------------------------------------------------------------
# Open write transaction detection
# ---------------------------------------------------------------------------


class TestHoldsWriteTransaction:
    @staticmethod
    def _sync_session(tmp_path):
        import sqlalchemy as sa
        from sqlalchemy.orm import Session as SqlAlchemySession

        engine = sa.create_engine(f"sqlite:///{tmp_path / 'a.db'}")
        table = sa.Table("items", sa.MetaData(), sa.Column("id", sa.Integer, primary_key=True))
        table.metadata.create_all(engine)
        return engine, table, SqlAlchemySession(engine)

    def test_no_bound_session(self):
        assert Session.holds_write_transaction() is False

    def test_a_mock_session(self):
        with Session.use(MagicMock()):
            assert Session.holds_write_transaction() is False

    def test_a_sync_session_follows_its_writes(self, tmp_path):
        import sqlalchemy as sa

        engine, table, session = self._sync_session(tmp_path)
        try:
            with Session.use(session):
                assert Session.holds_write_transaction() is False
                session.execute(sa.select(table))
                assert Session.holds_write_transaction() is False
                session.execute(table.insert().values(id=1))
                assert Session.holds_write_transaction() is True
                session.commit()
                assert Session.holds_write_transaction() is False
        finally:
            session.close()
            engine.dispose()

    def test_a_pending_add_without_flush_holds_no_lock(self, tmp_path):
        import sqlalchemy as sa
        from sqlalchemy.orm import Session as SqlAlchemySession
        from sqlalchemy.orm import declarative_base

        base = declarative_base()

        class Row(base):
            __tablename__ = "rows"
            id = sa.Column(sa.Integer, primary_key=True)

        engine = sa.create_engine(f"sqlite:///{tmp_path / 'p.db'}")
        base.metadata.create_all(engine)
        session = SqlAlchemySession(engine)
        try:
            with Session.use(session):
                session.add(Row(id=1))
                assert Session.holds_write_transaction() is False
                session.flush()
                assert Session.holds_write_transaction() is True
        finally:
            session.close()
            engine.dispose()

    def test_the_check_runs_inside_a_tenant_scope(self, tmp_path):
        from stackemic.core.identity.tenancy import tenant_scope

        engine, table, session = self._sync_session(tmp_path)
        try:
            session.execute(table.insert().values(id=1))
            with Session.use(session), tenant_scope("t1"):
                assert Session.holds_write_transaction() is True
        finally:
            session.close()
            engine.dispose()

    @pytest.mark.asyncio
    async def test_an_async_session_follows_its_writes(self, tmp_path):
        pytest.importorskip("aiosqlite")
        import sqlalchemy as sa
        from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'b.db'}")
        table = sa.Table("items", sa.MetaData(), sa.Column("id", sa.Integer, primary_key=True))
        async with engine.begin() as connection:
            await connection.run_sync(table.metadata.create_all)
        session = AsyncSession(engine)
        try:
            with Session.use(session):
                await session.execute(table.insert().values(id=1))
                assert Session.holds_write_transaction() is True
                await session.commit()
                assert Session.holds_write_transaction() is False
                async with session.begin():
                    assert Session.holds_write_transaction() is False
        finally:
            await session.close()
            await engine.dispose()


# ---------------------------------------------------------------------------
# Reads that do not block the event loop, and the end of a read transaction
# ---------------------------------------------------------------------------


def _row_session(tmp_path, *, expire_on_commit=True):
    import sqlalchemy as sa
    from sqlalchemy.orm import Session as SqlAlchemySession
    from sqlalchemy.orm import declarative_base

    base = declarative_base()

    class Row(base):
        __tablename__ = "rows"
        id = sa.Column(sa.Integer, primary_key=True)
        name = sa.Column(sa.String, nullable=False, default="")

    engine = sa.create_engine(
        f"sqlite:///{tmp_path / 'rows.db'}", connect_args={"check_same_thread": False}
    )
    base.metadata.create_all(engine)
    with SqlAlchemySession(engine) as setup:
        setup.add(Row(id=1, name="first"))
        setup.commit()
    return engine, Row, SqlAlchemySession(engine, expire_on_commit=expire_on_commit)


def _serving_loop_row_session(tmp_path):
    import sqlalchemy as sa
    from sqlalchemy.orm import Session as SqlAlchemySession
    from stackemic.databases.pool import ServingLoopQueuePool

    _engine, Row, _session = _row_session(tmp_path)
    _session.close()
    _engine.dispose()
    engine = sa.create_engine(
        f"sqlite:///{tmp_path / 'rows.db'}",
        poolclass=ServingLoopQueuePool,
        pool_size=1,
        max_overflow=0,
        pool_timeout=5.0,
        connect_args={"check_same_thread": False},
    )
    return engine, Row, SqlAlchemySession(engine)


class TestAget:
    @pytest.mark.asyncio
    async def test_a_pool_that_can_wait_reads_in_a_worker_thread_on_a_serving_loop(self, tmp_path):
        import sqlalchemy as sa
        from stackemic.databases.pool import mark_serving_loop

        engine, Row, session = _row_session(tmp_path)
        mark_serving_loop()
        readers: list[int] = []
        sa.event.listen(
            session, "do_orm_execute", lambda _state: readers.append(threading.get_ident())
        )
        try:
            with Session.use(session):
                row = await Session.aget(Row, 1)
            assert row.name == "first"
            assert readers
            assert threading.get_ident() not in readers
        finally:
            session.close()
            engine.dispose()

    @pytest.mark.asyncio
    async def test_later_reads_of_the_transaction_take_no_new_checkout(self, tmp_path):
        import sqlalchemy as sa
        from stackemic.databases.pool import mark_serving_loop

        engine, Row, session = _row_session(tmp_path)
        mark_serving_loop()
        checkouts: list[int] = []
        sa.event.listen(engine, "checkout", lambda *_args: checkouts.append(threading.get_ident()))
        try:
            with Session.use(session):
                await Session.aget(Row, 1)
                assert session.execute(sa.select(Row)).scalars().all()
            assert len(checkouts) == 1
            assert checkouts[0] != threading.get_ident()
        finally:
            session.close()
            engine.dispose()

    @pytest.mark.asyncio
    async def test_a_loop_that_serves_no_request_reads_directly(self, tmp_path):
        import sqlalchemy as sa

        engine, Row, session = _row_session(tmp_path)
        readers: list[int] = []
        sa.event.listen(
            session, "do_orm_execute", lambda _state: readers.append(threading.get_ident())
        )
        try:
            with Session.use(session):
                assert (await Session.aget(Row, 1)).name == "first"
            assert readers == [threading.get_ident()]
        finally:
            session.close()
            engine.dispose()

    @pytest.mark.asyncio
    async def test_a_free_connection_of_the_serving_loop_pool_is_read_on_the_loop(self, tmp_path):
        import sqlalchemy as sa
        from stackemic.databases.pool import mark_serving_loop

        engine, Row, session = _serving_loop_row_session(tmp_path)
        readers: list[int] = []
        sa.event.listen(
            session, "do_orm_execute", lambda _state: readers.append(threading.get_ident())
        )
        try:
            mark_serving_loop()
            with Session.use(session):
                assert (await Session.aget(Row, 1)).name == "first"
            assert readers == [threading.get_ident()]
        finally:
            session.close()
            engine.dispose()

    @pytest.mark.asyncio
    async def test_a_full_serving_loop_pool_moves_the_read_to_a_worker_thread(self, tmp_path):
        import time

        import sqlalchemy as sa
        from stackemic.databases.pool import mark_serving_loop

        engine, Row, session = _serving_loop_row_session(tmp_path)
        readers: list[int] = []
        sa.event.listen(
            session, "do_orm_execute", lambda _state: readers.append(threading.get_ident())
        )
        held = engine.connect()
        releaser = threading.Timer(0.2, held.close)
        try:
            mark_serving_loop()
            releaser.start()
            started = time.monotonic()
            with Session.use(session):
                assert (await Session.aget(Row, 1)).name == "first"
            assert time.monotonic() - started >= 0.2
            assert readers[-1] != threading.get_ident()
        finally:
            releaser.join()
            session.close()
            engine.dispose()

    @pytest.mark.asyncio
    async def test_a_session_that_is_not_sqlalchemy_reads_on_the_event_loop(self):
        readers: list[int] = []

        class Store:
            def get(self, model, identity):
                readers.append(threading.get_ident())
                return (model, identity)

        with Session.use(Store()):
            assert await Session.aget("model", 3) == ("model", 3)
        assert readers == [threading.get_ident()]

    @pytest.mark.asyncio
    async def test_an_awaitable_get_is_awaited(self):
        class AsyncStore:
            async def get(self, model, identity):
                return (model, identity)

        with Session.use(AsyncStore()):
            assert await Session.aget("model", 4) == ("model", 4)

    @pytest.mark.asyncio
    async def test_aget_takes_a_model_and_an_identity(self):
        with pytest.raises(TypeError, match="model"):
            await Session.aget()

    @pytest.mark.asyncio
    async def test_aget_without_a_bound_session_raises(self):
        with pytest.raises(RuntimeError, match="No Session bound"):
            await Session.aget("model", 1)

    @pytest.mark.asyncio
    async def test_a_read_in_a_worker_thread_keeps_its_transaction(self, tmp_path):
        import sqlalchemy as sa
        from stackemic.core.session import end_read_transaction
        from stackemic.databases.pool import mark_serving_loop

        engine, Row, session = _row_session(tmp_path)
        mark_serving_loop()
        started = threading.Event()
        proceed = threading.Event()

        def hold(_state) -> None:
            started.set()
            proceed.wait(5)

        try:
            with Session.use(session):
                session.connection()
                sa.event.listen(session, "do_orm_execute", hold)
                read = asyncio.create_task(Session.aget(Row, 1))
                assert await asyncio.to_thread(started.wait, 5)
                assert end_read_transaction(session, expire=False) is False
                proceed.set()
                assert (await read).name == "first"
                assert end_read_transaction(session, expire=False) is True
        finally:
            proceed.set()
            session.close()
            engine.dispose()


class TestEndReadTransaction:
    def test_without_expire_the_loaded_objects_keep_their_state(self, tmp_path):
        import sqlalchemy as sa
        from stackemic.core.session import end_read_transaction

        engine, Row, session = _row_session(tmp_path, expire_on_commit=False)
        try:
            row = session.get(Row, 1)
            assert engine.pool.checkedout() == 1
            assert end_read_transaction(session, expire=False) is True
            assert session.in_transaction() is False
            assert engine.pool.checkedout() == 0
            assert sa.inspect(row).expired is False
            assert row.name == "first"
            assert engine.pool.checkedout() == 0
        finally:
            session.close()
            engine.dispose()

    def test_with_expire_the_loaded_objects_load_again(self, tmp_path):
        import sqlalchemy as sa
        from stackemic.core.session import end_read_transaction

        engine, Row, session = _row_session(tmp_path, expire_on_commit=False)
        try:
            row = session.get(Row, 1)
            assert end_read_transaction(session, expire=True) is True
            assert engine.pool.checkedout() == 0
            assert sa.inspect(row).expired is True
        finally:
            session.close()
            engine.dispose()

    def test_release_read_transaction_ends_the_bound_transaction_with_expire(self, tmp_path):
        import sqlalchemy as sa

        engine, Row, session = _row_session(tmp_path, expire_on_commit=False)
        try:
            with Session.use(session):
                row = session.get(Row, 1)
                assert Session.release_read_transaction() is True
            assert sa.inspect(row).expired is True
            assert engine.pool.checkedout() == 0
        finally:
            session.close()
            engine.dispose()

    @pytest.mark.parametrize("flush", [False, True])
    def test_uncommitted_writes_keep_the_transaction(self, tmp_path, flush):
        from stackemic.core.session import end_read_transaction

        engine, Row, session = _row_session(tmp_path)
        try:
            session.get(Row, 1)
            session.add(Row(id=2, name="second"))
            if flush:
                session.flush()
            assert end_read_transaction(session, expire=False) is False
            assert session.in_transaction() is True
            assert engine.pool.checkedout() == 1
        finally:
            session.close()
            engine.dispose()

    @pytest.mark.asyncio
    async def test_a_transaction_without_a_connection_ends_without_a_checkout(self, tmp_path):
        import sqlalchemy as sa
        from stackemic.core.session import end_read_transaction
        from stackemic.databases.pool import ServingLoopQueuePool, mark_serving_loop

        engine = sa.create_engine(
            f"sqlite:///{tmp_path / 'empty.db'}",
            poolclass=ServingLoopQueuePool,
            pool_size=1,
            max_overflow=0,
            connect_args={"check_same_thread": False},
        )
        metadata = sa.MetaData()
        sa.Table("items", metadata, sa.Column("id", sa.Integer, primary_key=True))
        metadata.create_all(engine)
        from sqlalchemy.orm import Session as SqlAlchemySession

        session = SqlAlchemySession(engine)
        held = engine.connect()
        try:
            mark_serving_loop()
            # The transaction begins, but it has no connection: it holds no lock.
            session.begin()
            assert session.in_transaction() is True
            assert end_read_transaction(session, expire=False) is True
            assert session.in_transaction() is False
            assert engine.pool.checkedout() == 1
        finally:
            held.close()
            session.close()
            engine.dispose()

    def test_no_transaction_and_no_session_end_nothing(self, tmp_path):
        from stackemic.core.session import end_read_transaction

        engine, _Row, session = _row_session(tmp_path)
        try:
            assert end_read_transaction(session, expire=False) is False
            assert end_read_transaction(None, expire=False) is False
            assert end_read_transaction(MagicMock(), expire=False) is False
        finally:
            session.close()
            engine.dispose()
