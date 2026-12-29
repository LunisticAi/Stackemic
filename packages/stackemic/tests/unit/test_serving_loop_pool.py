"""A checkout on a serving event loop never waits for a full connection pool."""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time

import pytest
from sqlalchemy import create_engine, exc
from sqlalchemy.pool import NullPool, StaticPool
from stackemic.databases import SQLite
from stackemic.databases.pool import (
    ServingLoopCheckoutRefused,
    ServingLoopQueuePool,
    mark_serving_loop,
    on_serving_loop,
)


def _engine(tmp_path, *, max_overflow=0, pool_timeout=5.0):
    return create_engine(
        f"sqlite:///{tmp_path / 'pool.db'}",
        poolclass=ServingLoopQueuePool,
        pool_size=1,
        max_overflow=max_overflow,
        pool_timeout=pool_timeout,
        connect_args={"check_same_thread": False},
    )


async def test_a_serving_loop_checkout_fails_at_once_when_the_pool_is_full(tmp_path):
    engine = _engine(tmp_path)
    held = engine.connect()
    try:
        mark_serving_loop()
        started = time.monotonic()
        with pytest.raises(ServingLoopCheckoutRefused, match="serving event loop") as refused:
            engine.connect()
        assert time.monotonic() - started < 4.0
        # Code that handles a pool timeout also handles this refusal.
        assert isinstance(refused.value, exc.TimeoutError)
    finally:
        held.close()
        engine.dispose()


async def test_a_serving_loop_checkout_takes_a_free_connection(tmp_path):
    engine = _engine(tmp_path)
    try:
        mark_serving_loop()
        with engine.connect() as connection:
            assert connection.exec_driver_sql("SELECT 1").scalar() == 1
    finally:
        engine.dispose()


async def test_a_serving_loop_checkout_opens_an_overflow_connection(tmp_path):
    engine = _engine(tmp_path, max_overflow=1)
    held = engine.connect()
    try:
        mark_serving_loop()
        with engine.connect() as overflow:
            assert overflow.exec_driver_sql("SELECT 1").scalar() == 1
    finally:
        held.close()
        engine.dispose()


async def test_a_worker_thread_of_a_serving_loop_waits_for_a_connection(tmp_path):
    engine = _engine(tmp_path)
    held = engine.connect()
    mark_serving_loop()
    releaser = threading.Timer(0.2, held.close)
    releaser.start()
    try:
        connection = await asyncio.to_thread(engine.connect)
        connection.close()
    finally:
        releaser.join()
        engine.dispose()


async def test_an_event_loop_that_serves_no_request_waits_for_the_pool_timeout(tmp_path):
    engine = _engine(tmp_path, pool_timeout=0.2)
    held = engine.connect()

    def checkout_on_a_private_loop() -> tuple[type[BaseException], float]:
        async def checkout() -> tuple[type[BaseException], float]:
            started = time.monotonic()
            try:
                engine.connect()
            except exc.TimeoutError as error:
                return type(error), time.monotonic() - started
            raise AssertionError("the checkout did not wait for the pool timeout")

        return asyncio.run(checkout())

    try:
        mark_serving_loop()
        kind, waited = await asyncio.to_thread(checkout_on_a_private_loop)
    finally:
        held.close()
        engine.dispose()
    assert kind is exc.TimeoutError
    assert waited >= 0.2


def test_a_thread_without_an_event_loop_waits_for_the_pool_timeout(tmp_path):
    engine = _engine(tmp_path, pool_timeout=0.2)
    held = engine.connect()
    try:
        started = time.monotonic()
        with pytest.raises(exc.TimeoutError) as raised:
            engine.connect()
        assert type(raised.value) is exc.TimeoutError
        assert time.monotonic() - started >= 0.2
    finally:
        held.close()
        engine.dispose()


async def test_only_a_marked_loop_is_a_serving_loop():
    assert on_serving_loop() is False
    mark_serving_loop()
    mark_serving_loop()
    assert on_serving_loop() is True


def test_a_thread_without_an_event_loop_is_not_on_a_serving_loop():
    mark_serving_loop()
    assert on_serving_loop() is False


def test_a_recreated_pool_keeps_the_guard(tmp_path):
    engine = _engine(tmp_path)
    engine.dispose()
    assert type(engine.pool) is ServingLoopQueuePool


def test_a_file_database_uses_the_serving_loop_pool(tmp_path):
    runtime = SQLite(str(tmp_path / "app.db"), pool_size=3, pool_timeout_seconds=1.5).build()
    try:
        pool = runtime.engine.pool
        assert type(pool) is ServingLoopQueuePool
        assert pool.size() == 3
        assert pool.timeout() == 1.5
    finally:
        runtime.engine.dispose()


def test_an_in_memory_database_keeps_its_single_connection_pool():
    runtime = SQLite(db_url="sqlite://").build()
    try:
        assert type(runtime.engine.pool) is StaticPool
    finally:
        runtime.engine.dispose()


def test_a_named_memory_uri_gets_the_same_pool_as_a_file() -> None:
    runtime = SQLite(
        db_url="sqlite:///file:stackemic_pool_guard?mode=memory&cache=shared&uri=true"
    ).build()
    try:
        assert type(runtime.engine.pool) is ServingLoopQueuePool
    finally:
        runtime.engine.dispose()


def test_a_pool_class_in_engine_options_wins(tmp_path):
    runtime = SQLite(str(tmp_path / "app.db"), engine_options={"poolclass": NullPool}).build()
    try:
        assert type(runtime.engine.pool) is NullPool
    finally:
        runtime.engine.dispose()


@pytest.mark.parametrize(
    "error",
    [
        ServingLoopCheckoutRefused("no connection is free"),
        exc.TimeoutError("QueuePool limit of size 1 overflow 0 reached"),
    ],
)
def test_a_full_pool_is_classified_as_pool_exhaustion(tmp_path, error):
    classified = SQLite(str(tmp_path / "app.db")).classify_error(error)
    assert classified is not None
    assert classified.code == "database_pool_exhausted"


def test_a_connection_that_returns_after_the_close_is_closed(tmp_path) -> None:
    # A background thread can end its last statement after the application closed its database.
    engine = create_engine(f"sqlite:///{tmp_path}/late.db", poolclass=ServingLoopQueuePool)
    late = engine.connect()
    driver_connection = late.connection.driver_connection
    engine.dispose()
    assert late.exec_driver_sql("SELECT 1").scalar_one() == 1

    late.close()

    with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
        driver_connection.execute("SELECT 1")
    with engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT 1").scalar_one() == 1
    engine.dispose()
