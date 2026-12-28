"""In-process live feed: one bus for each application, streamed over WebSockets.

Publishers call :meth:`LiveBus.publish`. A WebSocket endpoint calls
:meth:`LiveBus.stream`. Each subscription starts with one ``reset`` event for
each topic: the subscriber reads the current state, then applies events. A
subscriber that falls behind gets a new ``reset`` for each topic.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

from stackemic.core.errors import UnavailableInWorkerError

if TYPE_CHECKING:
    from stackemic.websocket import WebSocketConnection

__all__ = ["LiveBus", "LiveEvent", "LiveMessage", "LiveSubscription", "QUEUE_LIMIT"]

QUEUE_LIMIT = 1024
MAX_TOPICS = 64
MAX_TOPIC_CHARS = 200
TABLE_TOPIC_PREFIX = "tables."


@dataclass(frozen=True)
class LiveEvent:
    """One change on one topic. ``reset`` means: read the current state again."""

    topic: str
    kind: Literal["event", "reset"]
    key: str | None = None
    data: Mapping[str, Any] = field(default_factory=dict)

    def message(self) -> dict[str, Any]:
        """Return the JSON that the WebSocket sends."""
        return {"topic": self.topic, "kind": self.kind, "key": self.key, "data": dict(self.data)}


class LiveMessage(BaseModel):
    """Message type of a live feed WebSocket endpoint."""

    topic: str
    kind: Literal["event", "reset"]
    key: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)


def _validated_topics(topics: Sequence[str]) -> tuple[str, ...]:
    if isinstance(topics, str) or not topics:
        raise ValueError("topics must be a non-empty list of topic names")
    if len(topics) > MAX_TOPICS:
        raise ValueError(f"a subscription takes at most {MAX_TOPICS} topics")
    seen: set[str] = set()
    for topic in topics:
        if not isinstance(topic, str) or not topic or len(topic) > MAX_TOPIC_CHARS:
            raise ValueError(
                f"a topic must be a non-empty string of at most {MAX_TOPIC_CHARS} characters"
            )
        if topic in seen:
            raise ValueError(f"topic {topic!r} is listed twice")
        seen.add(topic)
    return tuple(topics)


class LiveSubscription:
    """Async context manager and async iterator over the events of some topics."""

    def __init__(self, bus: LiveBus, topics: tuple[str, ...]) -> None:
        self._bus = bus
        self.topics = topics
        self.loop: asyncio.AbstractEventLoop | None = None
        self._queue: asyncio.Queue[LiveEvent] | None = None
        self._open = False

    async def __aenter__(self) -> LiveSubscription:
        self.loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue(maxsize=QUEUE_LIMIT)
        for topic in self.topics:
            self._queue.put_nowait(LiveEvent(topic, "reset"))
        self._open = True
        self._bus._register(self)
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        self._open = False
        self._bus._unregister(self)

    def __aiter__(self) -> LiveSubscription:
        return self

    async def __anext__(self) -> LiveEvent:
        if self._queue is None:
            raise RuntimeError("enter the subscription before you read it")
        return await self._queue.get()

    def _offer(self, event: LiveEvent) -> None:
        queue = self._queue
        if not self._open or queue is None:
            return
        if queue.full():
            while not queue.empty():
                queue.get_nowait()
            for topic in self.topics:
                queue.put_nowait(LiveEvent(topic, "reset"))
            return
        queue.put_nowait(event)


class LiveBus:
    """Topic bus of one application. ``publish`` is safe to call from any thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscriptions: set[LiveSubscription] = set()
        self._send: Callable[..., None] | None = None

    def forward_to(self, send: Callable[..., None]) -> None:
        """In a worker, publish to the subscribers of the main process."""

        self._send = send

    def _register(self, subscription: LiveSubscription) -> None:
        with self._lock:
            self._subscriptions.add(subscription)

    def _unregister(self, subscription: LiveSubscription) -> None:
        with self._lock:
            self._subscriptions.discard(subscription)

    def has_subscribers(self, topic: str) -> bool:
        with self._lock:
            return any(topic in subscription.topics for subscription in self._subscriptions)

    def has_table_subscribers(self) -> bool:
        with self._lock:
            return any(
                topic.startswith(TABLE_TOPIC_PREFIX)
                for subscription in self._subscriptions
                for topic in subscription.topics
            )

    def subscribe(self, topics: Sequence[str]) -> LiveSubscription:
        if self._send is not None:
            raise UnavailableInWorkerError(
                "live.subscribe() and live.stream() run only in the main process. "
                "Remove the endpoint from workers.py."
            )
        return LiveSubscription(self, _validated_topics(topics))

    def publish(
        self, topic: str, *, key: str | None = None, data: Mapping[str, Any] | None = None
    ) -> None:
        if self._send is not None:
            self._send("live.publish", topic, key, dict(data or {}))
            return
        with self._lock:
            targets = [s for s in self._subscriptions if topic in s.topics]
        if not targets:
            return
        event = LiveEvent(topic, "event", key, dict(data or {}))
        try:
            current = asyncio.get_running_loop()
        except RuntimeError:
            current = None
        for subscription in targets:
            loop = subscription.loop
            if loop is None:
                continue
            if loop is current:
                subscription._offer(event)
                continue
            try:
                loop.call_soon_threadsafe(subscription._offer, event)
            except RuntimeError:
                self._unregister(subscription)

    def note_change(
        self,
        table: Any,
        key: Any,
        operation: Literal["insert", "update", "delete"] = "update",
    ) -> None:
        """Announce one row change that the ORM does not see, such as a Core ``UPDATE``.

        ``table`` is a mapped class, a ``Table``, or a table name, and ``key`` is the row ID.
        The change waits in the bound ``Session``. When that session commits, it goes to the
        ``tables.<table>`` topic and to the change hooks, like a change of an ORM flush. A
        rollback drops it.

        Raises:
            RuntimeError: No ``Session`` is bound.
            ValueError: The table name or the key is empty, or the operation is unknown.
            TypeError: ``table`` is not a mapped class, a ``Table``, or a string.
        """
        from stackemic.core.contracts.changes import RowChange, note_change
        from stackemic.core.session import Session

        name = _table_name(table)
        row_id = "" if key is None else str(key)
        if not name or not row_id:
            raise ValueError("live.note_change() needs a table name and a row key")
        if operation not in ("insert", "update", "delete"):
            raise ValueError("live.note_change() operation must be 'insert', 'update', or 'delete'")
        session = Session.get()
        if session is None:
            raise RuntimeError(
                "live.note_change() needs a bound Session: call it in an endpoint transaction "
                "or in a durable job boundary, before the commit."
            )
        note_change(
            getattr(session, "sync_session", session),
            RowChange(name, row_id, operation, "local", None),
        )

    async def stream(self, websocket: WebSocketConnection, topics: Sequence[str]) -> None:
        """Send the events of ``topics`` to ``websocket`` until the client disconnects."""
        async with self.subscribe(topics) as subscription:
            if not websocket.is_connected:
                await websocket.accept()
            await websocket.ready()
            reader = asyncio.ensure_future(_drain(websocket))
            try:
                while True:
                    waiter = asyncio.ensure_future(subscription.__anext__())
                    done, _ = await asyncio.wait(
                        {reader, waiter}, return_when=asyncio.FIRST_COMPLETED
                    )
                    if waiter not in done:
                        waiter.cancel()
                        return
                    await websocket.send_json(waiter.result().message())
            finally:
                reader.cancel()


def _table_name(table: Any) -> str:
    if isinstance(table, str):
        return table
    mapped = getattr(table, "__table__", table)
    name = getattr(mapped, "name", None)
    if not isinstance(name, str) or not hasattr(mapped, "columns"):
        raise TypeError("live.note_change() table must be a mapped class, a Table, or a table name")
    return name


async def _drain(websocket: WebSocketConnection) -> None:
    await websocket.wait_for_disconnect()
