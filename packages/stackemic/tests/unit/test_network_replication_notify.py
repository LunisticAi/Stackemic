"""The change notifier: debounced, one notice per peer, failures dropped."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from typing import Any

from stackemic.mesh import PeerUnavailableError
from stackemic.runtime.network.replication import notify
from stackemic.runtime.network.replication.notify import NUDGE_DEBOUNCE_SECONDS, ChangeNotifier


def runtime_with(peers: list[str], loop: asyncio.AbstractEventLoop | None) -> Any:
    sessions = [SimpleNamespace(node_id=peer, connection=peer) for peer in peers]
    return SimpleNamespace(
        _loop=loop,
        node_id="self",
        peers=SimpleNamespace(view_sessions=lambda: sessions),
        config=SimpleNamespace(max_message_bytes=65_536),
    )


def stub_ends(monkeypatch) -> None:
    monkeypatch.setattr(
        ChangeNotifier, "_read_ends", lambda self: {"epoch": "e", "live": 3, "bulk": 8}
    )


async def test_pokes_inside_the_debounce_send_one_notice_per_peer(monkeypatch) -> None:
    sent: list[tuple[str, dict[str, Any]]] = []

    async def fake_request(connection, op, body, **options):
        sent.append((connection, {"op": op, **body}))
        return {}

    monkeypatch.setattr(notify, "request", fake_request)
    stub_ends(monkeypatch)
    notifier = ChangeNotifier(runtime_with(["a", "b"], asyncio.get_running_loop()))
    for _ in range(5):
        notifier.poke()
    await asyncio.sleep(NUDGE_DEBOUNCE_SECONDS * 4)
    assert sorted(peer for peer, _ in sent) == ["a", "b"]
    assert sent[0][1] == {"op": "repl.nudge", "epoch": "e", "live": 3, "bulk": 8}


async def test_a_failed_notice_is_logged_and_dropped(monkeypatch, caplog) -> None:
    async def failing_request(connection, op, body, **options):
        raise PeerUnavailableError("gone")

    monkeypatch.setattr(notify, "request", failing_request)
    stub_ends(monkeypatch)
    notifier = ChangeNotifier(runtime_with(["a"], asyncio.get_running_loop()))
    with caplog.at_level(logging.DEBUG, logger="stackemic.network"):
        notifier.poke()
        await asyncio.sleep(NUDGE_DEBOUNCE_SECONDS * 4)
    assert "replication notice to a failed" in caplog.text
    assert notifier._sending == set()


async def test_poke_before_start_does_nothing() -> None:
    notifier = ChangeNotifier(runtime_with(["a"], None))
    notifier.poke()
    await asyncio.sleep(NUDGE_DEBOUNCE_SECONDS * 2)
    assert notifier._timer is None
    assert notifier._sending == set()
