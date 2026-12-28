from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from stackemic.runtime.network import peers as peers_module


class _Connection:
    def __init__(self) -> None:
        self.closed_reason: str | None = None

    async def close(self, code: int, reason: str) -> None:
        self.closed_reason = reason


def _manager() -> peers_module.PeerManager:
    manager = peers_module.PeerManager.__new__(peers_module.PeerManager)
    manager._sessions = {}
    manager._tasks = set()
    # These tests cover the session swap, not the node events that it publishes.
    manager._mark_nodes_changed = lambda: None
    manager.runtime = SimpleNamespace(
        replication=SimpleNamespace(session_opened=lambda session: None)
    )
    return manager


def _session(dialer: str) -> SimpleNamespace:
    return SimpleNamespace(node_id="peer", dialer=dialer, light=False, connection=_Connection())


@pytest.mark.asyncio
async def test_duplicate_session_keeps_serving_for_the_grace_period(monkeypatch) -> None:
    # The other node may still send a request on the losing connection until it applies the
    # same rule, so the connection closes only after the grace period.
    monkeypatch.setattr(peers_module, "DUPLICATE_CLOSE_GRACE_SECONDS", 0.05)
    manager = _manager()
    later, kept = _session("node-b"), _session("node-a")

    manager._register_session(later)
    manager._register_session(kept)
    await asyncio.sleep(0)

    assert manager._sessions["peer"] is kept
    assert later.connection.closed_reason is None
    await asyncio.sleep(0.1)
    assert later.connection.closed_reason == "duplicate"
    assert kept.connection.closed_reason is None


@pytest.mark.asyncio
async def test_duplicate_session_with_the_higher_dialer_loses_when_it_arrives_second(
    monkeypatch,
) -> None:
    monkeypatch.setattr(peers_module, "DUPLICATE_CLOSE_GRACE_SECONDS", 0.0)
    manager = _manager()
    kept, later = _session("node-a"), _session("node-b")

    manager._register_session(kept)
    manager._register_session(later)
    await asyncio.sleep(0.01)

    assert manager._sessions["peer"] is kept
    assert later.connection.closed_reason == "duplicate"
