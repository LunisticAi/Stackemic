from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

import pytest
from stackemic.plugins.auth.providers.api_keys import APIKeyProvider
from stackemic.websocket import ConnectionManager

RAW_KEY = "sk_0123456789abcdef_" + ("s" * 32)


class _Request:
    headers = {"X-API-Key": RAW_KEY}


@dataclass
class _KeyRecord:
    user: object
    calls: int = 0

    def verify_key(self, raw_key: str) -> bool:
        self.calls += 1
        return raw_key == RAW_KEY


@pytest.mark.asyncio
@pytest.mark.benchmark
async def test_api_key_authentication_is_bounded_for_large_key_set() -> None:
    record = _KeyRecord(user=object())
    records = {f"{value:016x}": None for value in range(100_000)}
    records["0123456789abcdef"] = record
    loader_calls = 0

    async def load(locator: str):
        nonlocal loader_calls
        loader_calls += 1
        return records.get(locator)

    provider = APIKeyProvider(key_loader=load)
    start = time.perf_counter()
    user = await provider.authenticate(_Request())
    elapsed = time.perf_counter() - start

    assert user is record.user
    assert loader_calls == 1
    assert record.calls == 1
    assert elapsed < 0.05


class _BlockedConnection:
    def __init__(self, release: asyncio.Event) -> None:
        self.release = release
        self.closed = False

    async def send_json(self, _message) -> None:
        await self.release.wait()

    async def send_text(self, _message) -> None:
        await self.release.wait()

    async def send_bytes(self, _message) -> None:
        await self.release.wait()

    async def close(self, *, code: int, reason: str | None = None) -> None:
        self.closed = True


@pytest.mark.asyncio
@pytest.mark.benchmark
async def test_websocket_large_fanout_only_enqueues_per_peer() -> None:
    release = asyncio.Event()
    manager = ConnectionManager(queue_size=2, send_deadline=1.0)
    connections = [_BlockedConnection(release) for _ in range(1_000)]
    for connection in connections:
        manager.connect(connection, "fanout")

    start = time.perf_counter()
    sent = await manager.broadcast({"type": "event"}, "fanout")
    elapsed = time.perf_counter() - start

    assert sent == len(connections)
    assert elapsed < 0.5
    assert all(peer.queue.qsize() <= 1 for peer in manager._peers.values())

    release.set()
    await manager.close_all()
