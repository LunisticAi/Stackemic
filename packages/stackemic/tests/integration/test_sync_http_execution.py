from __future__ import annotations

import threading

import pytest
from stackemic import GET, BaseModel, Stack
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

from ._helpers import make_public_app

pytestmark = pytest.mark.integration

_blocked_started = threading.Event()
_blocked_release = threading.Event()
_timeout_started = threading.Event()
_timeout_release = threading.Event()


class SyncHttpProbe(Stack(BaseModel)):
    @GET("blocked")
    def blocked(self) -> dict[str, bool]:
        _blocked_started.set()
        _blocked_release.wait(timeout=10)
        return {"blocked": False}

    @GET("peer")
    async def peer(self) -> dict[str, str]:
        return {"peer": "responsive"}

    @GET("timeout")
    def timeout(self) -> dict[str, bool]:
        _timeout_started.set()
        _timeout_release.wait(timeout=2)
        return {"late": True}


def _route(app, name: str) -> str:
    return next(spec.path for spec in app.config.routes if spec.method_name == name)


def test_blocked_sync_request_does_not_block_async_peer() -> None:
    _blocked_started.clear()
    _blocked_release.clear()
    app = make_public_app("sync-http-concurrency", stacks=[SyncHttpProbe])
    blocked_responses = []

    with TestClient(app.app) as client:
        blocked = threading.Thread(
            target=lambda: blocked_responses.append(client.get(_route(app, "blocked")))
        )
        watchdog = threading.Timer(1.0, _blocked_release.set)
        watchdog.start()
        blocked.start()
        try:
            assert _blocked_started.wait(timeout=10)
            peer_response = client.get(_route(app, "peer"))
            assert not _blocked_release.is_set()
        finally:
            _blocked_release.set()
            blocked.join(timeout=2)
            watchdog.cancel()

    assert peer_response.status_code == 200
    assert peer_response.json() == {"peer": "responsive"}
    assert blocked_responses[0].status_code == 200


def test_sync_timeout_returns_before_blocking_handler_finishes() -> None:
    _timeout_started.clear()
    _timeout_release.clear()
    app = make_public_app(
        "sync-http-timeout",
        stacks=[SyncHttpProbe],
        request_timeout_seconds=0.03,
    )

    watchdog = threading.Timer(1.0, _timeout_release.set)
    with TestClient(app.app) as client:
        watchdog.start()
        try:
            response = client.get(_route(app, "timeout"))
            assert _timeout_started.is_set()
            assert not _timeout_release.is_set()
        finally:
            _timeout_release.set()
            watchdog.cancel()

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "request_timeout"
