"""Leased public listeners with real sockets and long-lived client connections."""

from __future__ import annotations

import asyncio
import socket
import time
from types import SimpleNamespace
from typing import Any

import pytest
from stackemic.runtime.application_service.listeners import ASGIListenerManager

_PROMPT_SECONDS = 2.0


class _HoldOpenProtocol(asyncio.Protocol):
    """Accept a connection and keep it open, like an SSE or WebSocket stream."""

    def __init__(self, **_kwargs: Any) -> None:
        self.transport: asyncio.BaseTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport


def _owner() -> SimpleNamespace:
    return SimpleNamespace(
        started=True,
        config=SimpleNamespace(
            http_protocol_class=_HoldOpenProtocol,
            ssl=None,
            backlog=16,
        ),
        server_state=SimpleNamespace(),
        lifespan=SimpleNamespace(state={}),
        servers=[],
    )


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


async def _open_client(port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    return await asyncio.open_connection("127.0.0.1", port)


async def _wait_for_open_connections(
    manager: ASGIListenerManager,
    port: int,
    expected: int,
) -> None:
    deadline = time.monotonic() + _PROMPT_SECONDS
    while time.monotonic() < deadline:
        listeners = [*manager.snapshot(), *manager.draining()]
        if any(item["port"] == port and item["open_connections"] == expected for item in listeners):
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"listener {port} never reported {expected} open connections")


async def _closed_by_server(reader: asyncio.StreamReader) -> bool:
    try:
        return await asyncio.wait_for(reader.read(), timeout=_PROMPT_SECONDS) == b""
    except ConnectionError:
        return True


@pytest.mark.asyncio
async def test_release_with_an_open_connection_lets_the_next_launcher_lease_the_port() -> None:
    owner = _owner()
    manager = ASGIListenerManager(lease_timeout_seconds=30)
    manager.attach(owner)
    first = await manager.acquire("127.0.0.1", 0)
    port = int(first["port"])
    _reader, writer = await _open_client(port)
    await _wait_for_open_connections(manager, port, 1)

    assert await asyncio.wait_for(manager.release(str(first["lease_id"])), _PROMPT_SECONDS)
    second = await asyncio.wait_for(manager.acquire("127.0.0.1", port), _PROMPT_SECONDS)

    assert second["port"] == port
    assert not writer.is_closing()
    assert [item["state"] for item in manager.draining()] == ["draining"]
    _second_reader, second_writer = await _open_client(port)
    second_writer.close()
    writer.close()
    await asyncio.wait_for(manager.close(), _PROMPT_SECONDS)
    assert owner.servers == []


@pytest.mark.asyncio
async def test_drain_closes_connections_left_on_a_released_listener() -> None:
    owner = _owner()
    manager = ASGIListenerManager(lease_timeout_seconds=0.2)
    manager.attach(owner)
    lease = await manager.acquire("127.0.0.1", 0)
    port = int(lease["port"])
    reader, writer = await _open_client(port)
    await _wait_for_open_connections(manager, port, 1)

    await manager.release(str(lease["lease_id"]))

    assert await _closed_by_server(reader)
    deadline = time.monotonic() + _PROMPT_SECONDS
    while manager.draining() and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    assert manager.draining() == []
    writer.close()
    await manager.close()


@pytest.mark.asyncio
async def test_reaper_retires_an_expired_listener_without_blocking_other_leases() -> None:
    owner = _owner()
    manager = ASGIListenerManager(lease_timeout_seconds=0.2, reap_interval_seconds=0.02)
    manager.attach(owner)
    expired = await manager.acquire("127.0.0.1", 0)
    expired_port = int(expired["port"])
    _reader, writer = await _open_client(expired_port)
    await _wait_for_open_connections(manager, expired_port, 1)

    deadline = time.monotonic() + _PROMPT_SECONDS
    while manager.snapshot() and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    assert manager.snapshot() == []
    other = await asyncio.wait_for(manager.acquire("127.0.0.1", 0), _PROMPT_SECONDS)
    renewed = await asyncio.wait_for(
        manager.heartbeat(str(other["lease_id"])),
        _PROMPT_SECONDS,
    )

    assert renewed["lease_id"] == other["lease_id"]
    writer.close()
    await manager.close()


@pytest.mark.asyncio
async def test_close_aborts_open_connections_promptly() -> None:
    owner = _owner()
    manager = ASGIListenerManager(lease_timeout_seconds=30)
    manager.attach(owner)
    serving = await manager.acquire("127.0.0.1", _free_port())
    released = await manager.acquire("127.0.0.1", _free_port())
    assert serving["port"] != released["port"]
    serving_reader, serving_writer = await _open_client(int(serving["port"]))
    released_reader, released_writer = await _open_client(int(released["port"]))
    await _wait_for_open_connections(manager, int(serving["port"]), 1)
    await _wait_for_open_connections(manager, int(released["port"]), 1)
    await manager.release(str(released["lease_id"]))

    await asyncio.wait_for(manager.close(), _PROMPT_SECONDS)

    assert await _closed_by_server(serving_reader)
    assert await _closed_by_server(released_reader)
    assert manager.snapshot() == []
    assert manager.draining() == []
    assert owner.servers == []
    serving_writer.close()
    released_writer.close()


@pytest.mark.asyncio
async def test_snapshot_reports_leases_and_open_connections_per_listener() -> None:
    manager = ASGIListenerManager(lease_timeout_seconds=30)
    manager.attach(_owner())
    first = await manager.acquire("127.0.0.1", 0)
    second = await manager.acquire("127.0.0.1", 0)
    port = int(first["port"])
    assert second["port"] == port
    _reader, writer = await _open_client(port)
    await _wait_for_open_connections(manager, port, 1)

    assert manager.snapshot() == [
        {
            "host": "127.0.0.1",
            "port": port,
            "url": f"http://127.0.0.1:{port}",
            "state": "serving",
            "leases": 2,
            "open_connections": 1,
        }
    ]
    writer.close()
    await manager.close()
