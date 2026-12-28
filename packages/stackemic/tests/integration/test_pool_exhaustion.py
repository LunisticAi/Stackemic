"""A full connection pool fails only the requests that need a connection.

The pool has one connection and no overflow, and the test holds that connection. The runtime keeps
answering requests that need no connection, as a health check does. A request that reads on the event loop fails at once
with ``database_pool_exhausted``. A request whose principal lookup waits for the pool fails after
the pool timeout, and the event loop answers other requests while it waits. A WebSocket handler
gives its connection back to the pool when it sends, so it does not hold the pool while it waits.
"""

from __future__ import annotations

import asyncio
import threading
import time

import anyio
import httpx
import pytest
import sqlalchemy
from stackemic import GET, BaseModel, SchemaManagementConfig, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.auth import Auth, AuthConfig
from stackemic.plugins.auth.providers import JWTConfig, JWTProvider
from stackemic.runtime.boot.app.lifespan import build_lifespan_context
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
from stackemic.websocket import WEBSOCKET, WebSocketConnection

pytestmark = pytest.mark.integration

POOL_TIMEOUT = 1.0
JWT = JWTConfig(secret_key="test-secret-for-pool-exhaustion-checks")
_proceed = threading.Event()


class PoolAccount(Stack(BaseModel)):
    __tablename__ = "pool_exhaustion_accounts"

    name: str = ""
    token_version: int = 0

    @GET("alive", auth=False)
    async def alive(self):
        return {"alive": True}

    @GET("count", auth=False)
    async def count(self):
        return {"count": Session.query(PoolAccount).count()}

    @GET("me", auth=True)
    async def me(self):
        return {"me": True}

    @WEBSOCKET("feed", auth=False)
    async def feed(self, websocket: WebSocketConnection):
        await websocket.accept()
        accounts = Session.query(PoolAccount).all()
        await websocket.send_json({"count": len(accounts)})
        # The handler waits for something other than its client, as a stream of output does.
        await anyio.to_thread.run_sync(_proceed.wait, 5)
        await websocket.send_json(
            {"expired": sqlalchemy.inspect(accounts[0]).expired, "name": accounts[0].name}
        )
        await websocket.close()

    @WEBSOCKET("write-feed", auth=False)
    async def write_feed(self, websocket: WebSocketConnection):
        await websocket.accept()
        Session.add(PoolAccount(name="pending"))
        await Session.aflush()
        await websocket.send_json({"written": True})
        await anyio.to_thread.run_sync(_proceed.wait, 5)
        # The receive commits the writes first.
        await websocket.receive_text()
        await websocket.send_json({"committed": True})


def build(tmp_path) -> Stackemic:
    app = Stackemic(
        "pool-exhaustion",
        stacks=[PoolAccount],
        database=SQLite(
            str(tmp_path / "pool.db"),
            pool_size=1,
            max_overflow=0,
            pool_timeout_seconds=POOL_TIMEOUT,
        ),
        plugins=[Auth(AuthConfig(jwt=JWT, user_model=PoolAccount))],
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        project_root=tmp_path,
    )
    initialize_managed_schema_if_needed(app)
    with app.database_runtime.session_local() as session:
        session.add(PoolAccount(id=1, name="principal"))
        session.commit()
    return app


async def test_a_full_pool_fails_only_the_requests_that_need_a_connection(tmp_path):
    app = build(tmp_path)
    engine = app.database_runtime.engine
    token = JWTProvider(JWT).create_access_token({"sub": "1"}, token_version=0)
    headers = {"Authorization": f"Bearer {token}"}
    try:
        async with build_lifespan_context(app)(app.app):
            transport = httpx.ASGITransport(app=app.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://app") as client:
                me = await client.get("/pool_exhaustion_accounts/me", headers=headers)
                assert me.status_code == 200, me.text

                async def timed(call) -> tuple[float, httpx.Response]:
                    started = time.monotonic()
                    answer = await call
                    return time.monotonic() - started, answer

                held = engine.connect()
                try:
                    waited, count = await timed(client.get("/pool_exhaustion_accounts/count"))
                    assert count.status_code == 503, count.text
                    assert count.json()["detail"]["code"] == "database_pool_exhausted"
                    assert waited < POOL_TIMEOUT / 2

                    lookup = asyncio.create_task(
                        timed(client.get("/pool_exhaustion_accounts/me", headers=headers))
                    )
                    await asyncio.sleep(POOL_TIMEOUT / 4)
                    assert not lookup.done()
                    # The principal lookup waits in a worker thread: the event loop answers.
                    waited, alive = await timed(client.get("/pool_exhaustion_accounts/alive"))
                    assert alive.status_code == 200, alive.text
                    assert alive.json() == {"alive": True}
                    assert waited < POOL_TIMEOUT / 4
                    waited, me = await lookup
                    assert me.status_code == 503, me.text
                    assert me.json()["detail"]["code"] == "database_pool_exhausted"
                    assert waited >= POOL_TIMEOUT * 0.9
                finally:
                    held.close()

                count = await client.get("/pool_exhaustion_accounts/count")
                assert count.status_code == 200, count.text
                assert count.json() == {"count": 1}
                me = await client.get("/pool_exhaustion_accounts/me", headers=headers)
                assert me.status_code == 200, me.text
        assert engine.pool.checkedout() == 0
    finally:
        engine.dispose()


def test_a_websocket_send_gives_the_connection_back_to_the_pool(tmp_path):
    app = build(tmp_path)
    engine = app.database_runtime.engine
    _proceed.clear()
    try:
        with TestClient(app.app) as client:
            with client.websocket_connect("/pool_exhaustion_accounts/feed") as websocket:
                assert websocket.receive_json() == {"count": 1}
                # The handler waits after its send and holds no pooled connection.
                assert engine.pool.checkedout() == 0
                _proceed.set()
                # The rows that the handler loaded keep their state: no new read.
                assert websocket.receive_json() == {"expired": False, "name": "principal"}
        assert engine.pool.checkedout() == 0
    finally:
        _proceed.set()
        engine.dispose()


def test_a_websocket_with_uncommitted_writes_keeps_its_transaction_at_a_send(tmp_path):
    app = build(tmp_path)
    engine = app.database_runtime.engine
    _proceed.clear()
    try:
        with TestClient(app.app) as client:
            with client.websocket_connect("/pool_exhaustion_accounts/write-feed") as websocket:
                assert websocket.receive_json() == {"written": True}
                assert engine.pool.checkedout() == 1
                _proceed.set()
                websocket.send_text("done")
                assert websocket.receive_json() == {"committed": True}
        assert engine.pool.checkedout() == 0
        with app.database_runtime.session_local() as session:
            names = sorted(row.name for row in session.query(PoolAccount).all())
        assert names == ["pending", "principal"]
    finally:
        _proceed.set()
        engine.dispose()
