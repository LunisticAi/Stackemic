"""The live feed streams table changes and application topics to a WebSocket client."""

from __future__ import annotations

import json
import time
from contextlib import contextmanager
from urllib.parse import quote

from sqlalchemy import update
from stackemic import POST, BaseModel, Session, Stack
from stackemic.live import LiveMessage
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed
from stackemic.websocket import WEBSOCKET, WebSocketConnection
from starlette.testclient import TestClient

from ._network_helpers import make_app


class FeedNote(BaseModel):
    __tablename__ = "feed_notes"
    title: str = ""


class Feed(Stack(FeedNote)):
    @WEBSOCKET("live", message_type=LiveMessage)
    async def live_feed(self, websocket: WebSocketConnection, topics: list[str]):
        await self.live.stream(websocket, topics)

    @POST("announce")
    async def announce(self) -> dict:
        self.live.publish("app.custom", data={"n": 1})
        return {"ok": True}

    @POST("rename")
    def rename(self, note_id: str, title: str, fail: bool = False) -> dict:
        Session.execute(update(FeedNote).where(FeedNote.id == note_id).values(title=title))
        self.live.note_change(FeedNote, note_id)
        if fail:
            raise RuntimeError("rename failed")
        return {"ok": True}


@contextmanager
def _client(tmp_path, name):
    app = make_app(
        tmp_path,
        name,
        network=None,
        stacks=[Feed],
        policy_defaults={"auth": {"enabled": False}},
        auth_policy=lambda spec, request, config: None,
    )
    initialize_managed_schema_if_needed(app)
    try:
        with TestClient(app.app) as client:
            yield app, client
    finally:
        app.database_runtime.engine.dispose()


def _url(topic):
    return "/feed_notes/live?topics=" + quote(json.dumps([topic]))


def _wait_for(check, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.02)
    return False


def test_a_connection_gets_reset_then_the_row_change(tmp_path) -> None:
    with _client(tmp_path, "feed-rows") as (app, client):
        with client.websocket_connect(_url("tables.feed_notes")) as ws:
            assert ws.receive_json() == {
                "topic": "tables.feed_notes",
                "kind": "reset",
                "key": None,
                "data": {},
            }
            with app.database_runtime.session_local() as session:
                note = FeedNote(title="a")
                session.add(note)
                session.commit()
                row_id = str(note.id)
            event = ws.receive_json()
        assert event["kind"] == "event"
        assert event["key"] == row_id
        assert event["data"]["operation"] == "insert"
        assert event["data"]["origin"] == "local"


def test_a_noted_core_update_reaches_the_feed_after_commit_only(tmp_path) -> None:
    with _client(tmp_path, "feed-core-update") as (app, client):
        with app.database_runtime.session_local() as session:
            note = FeedNote(title="a")
            session.add(note)
            session.commit()
            row_id = str(note.id)
        with client.websocket_connect(_url("tables.feed_notes")) as ws:
            assert ws.receive_json()["kind"] == "reset"
            failed = client.post(
                "/feed_notes/rename", json={"note_id": row_id, "title": "x", "fail": True}
            )
            assert failed.status_code == 500
            renamed = client.post("/feed_notes/rename", json={"note_id": row_id, "title": "b"})
            assert renamed.status_code == 201
            event = ws.receive_json()
        with app.database_runtime.session_local() as session:
            assert session.get(FeedNote, row_id).title == "b"
    # The failed call rolled back, so the first event is the one of the committed rename.
    assert event == {
        "topic": "tables.feed_notes",
        "kind": "event",
        "key": row_id,
        "data": {"operation": "update", "origin": "local", "node_id": None},
    }


def test_a_reconnect_gets_reset_again(tmp_path) -> None:
    with _client(tmp_path, "feed-reconnect") as (app, client):
        for _ in range(2):
            with client.websocket_connect(_url("app.custom")) as ws:
                assert ws.receive_json()["kind"] == "reset"


def test_an_app_topic_reaches_the_browser(tmp_path) -> None:
    with _client(tmp_path, "feed-app-topic") as (app, client):
        with client.websocket_connect(_url("app.custom")) as ws:
            assert ws.receive_json()["kind"] == "reset"
            assert client.post("/feed_notes/announce").status_code == 201
            event = ws.receive_json()
        assert (event["topic"], event["kind"], event["data"]) == ("app.custom", "event", {"n": 1})


def test_a_disconnect_ends_the_stream_and_removes_the_subscription(tmp_path) -> None:
    with _client(tmp_path, "feed-disconnect") as (app, client):
        with client.websocket_connect(_url("app.custom")) as ws:
            ws.receive_json()
            assert _wait_for(lambda: app.live.has_subscribers("app.custom"))
        assert _wait_for(lambda: not app.live.has_subscribers("app.custom"))
