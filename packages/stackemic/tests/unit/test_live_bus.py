from __future__ import annotations

import asyncio
import threading

import pytest
from sqlalchemy import Integer, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.orm import Session as SqlSession
from stackemic import Session
from stackemic.core.contracts.changes import PENDING_CHANGES, RowChange
from stackemic.live import MAX_TOPICS, QUEUE_LIMIT, LiveBus


class _NoteBase(DeclarativeBase):
    pass


class _Note(_NoteBase):
    __tablename__ = "noted_rows"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)


async def _next(subscription, timeout=2.0):
    return await asyncio.wait_for(subscription.__anext__(), timeout)


@pytest.mark.asyncio
async def test_a_subscription_starts_with_one_reset_for_each_topic():
    bus = LiveBus()
    async with bus.subscribe(["a", "b"]) as subscription:
        first = [await _next(subscription), await _next(subscription)]
    assert [(e.topic, e.kind) for e in first] == [("a", "reset"), ("b", "reset")]


@pytest.mark.asyncio
async def test_publish_reaches_only_subscribers_of_the_topic():
    bus = LiveBus()
    async with bus.subscribe(["a"]) as one, bus.subscribe(["b"]) as two:
        await _next(one)
        await _next(two)
        bus.publish("a", key="1", data={"n": 1})
        event = await _next(one)
        assert (event.topic, event.kind, event.key, dict(event.data)) == (
            "a",
            "event",
            "1",
            {"n": 1},
        )
        with pytest.raises(asyncio.TimeoutError):
            await _next(two, 0.1)


@pytest.mark.asyncio
async def test_publish_from_another_thread_reaches_the_subscriber():
    bus = LiveBus()
    async with bus.subscribe(["a"]) as subscription:
        await _next(subscription)
        thread = threading.Thread(target=lambda: bus.publish("a", key="x"))
        thread.start()
        event = await _next(subscription)
        thread.join()
    assert event.key == "x"


@pytest.mark.asyncio
async def test_a_full_queue_becomes_one_reset_for_each_topic():
    bus = LiveBus()
    async with bus.subscribe(["a", "b"]) as subscription:
        await _next(subscription)
        await _next(subscription)
        for _ in range(QUEUE_LIMIT + 1):
            bus.publish("a")
        events = []
        while True:
            try:
                events.append(await _next(subscription, 0.1))
            except asyncio.TimeoutError:
                break
    assert [(e.topic, e.kind) for e in events] == [("a", "reset"), ("b", "reset")]


@pytest.mark.parametrize(
    "topics",
    [[], [str(i) for i in range(MAX_TOPICS + 1)], [""], ["a", "a"], "a", ["x" * 201]],
)
def test_subscribe_refuses_invalid_topics(topics):
    with pytest.raises(ValueError):
        LiveBus().subscribe(topics)


@pytest.mark.asyncio
async def test_has_subscribers_and_has_table_subscribers_follow_open_subscriptions():
    bus = LiveBus()
    assert not bus.has_subscribers("a")
    assert not bus.has_table_subscribers()
    async with bus.subscribe(["a", "tables.t"]):
        assert bus.has_subscribers("a")
        assert not bus.has_subscribers("b")
        assert bus.has_table_subscribers()
    assert not bus.has_subscribers("a")
    assert not bus.has_table_subscribers()


@pytest.mark.asyncio
async def test_a_closed_subscription_gets_nothing():
    bus = LiveBus()
    subscription = bus.subscribe(["a"])
    async with subscription:
        await _next(subscription)
    bus.publish("a")
    with pytest.raises(asyncio.TimeoutError):
        await _next(subscription, 0.1)


def test_note_change_queues_a_row_change_in_the_bound_session():
    engine = create_engine("sqlite:///:memory:")
    with SqlSession(engine) as session, Session.use(session):
        LiveBus().note_change(_Note, 7)
        LiveBus().note_change("other_rows", "a", "delete")
        assert session.info[PENDING_CHANGES] == [
            RowChange("noted_rows", "7", "update", "local", None),
            RowChange("other_rows", "a", "delete", "local", None),
        ]
    engine.dispose()


def test_note_change_needs_a_bound_session():
    with pytest.raises(RuntimeError, match="bound Session"):
        LiveBus().note_change("noted_rows", 1)


@pytest.mark.parametrize(
    ("table", "key", "operation"),
    [
        ("", 1, "update"),
        ("noted_rows", "", "update"),
        ("noted_rows", 1, "upsert"),
        (object, 1, "update"),
    ],
)
def test_note_change_refuses_an_invalid_change(table, key, operation):
    engine = create_engine("sqlite:///:memory:")
    with SqlSession(engine) as session, Session.use(session):
        with pytest.raises((ValueError, TypeError)):
            LiveBus().note_change(table, key, operation)
        assert PENDING_CHANGES not in session.info
    engine.dispose()
