"""Generated public exports in a real browser against a live Stackemic app."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.tooling.testing import write_initial_revision
from stackemic.websocket import WEBSOCKET, ConnectionManager, WebSocketConnection
from starlette.responses import FileResponse, HTMLResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from .test_js_client_live_calls import _free_port, _start_server

_PAGE = """<!doctype html>
<span id="state"></span><span id="revision"></span>
<script nonce="stackemic-test" src="/bundle.js"></script>
"""
_PAGE_POLICY = "default-src 'none'; script-src 'nonce-stackemic-test'; connect-src 'self'"


def _with_page(app: ASGIApp, page_directory: Path) -> ASGIApp:
    """Serve the test page and its bundle from the origin of the app."""

    async def serve(scope: Scope, receive: Receive, send: Send) -> None:
        target = app
        if scope["type"] == "http" and scope["path"] == "/test-ui":
            target = HTMLResponse(_PAGE, headers={"Content-Security-Policy": _PAGE_POLICY})
        elif scope["type"] == "http" and scope["path"] == "/bundle.js":
            target = FileResponse(page_directory / "bundle.js")
        await target(scope, receive, send)

    return serve


@pytest.mark.e2e
def test_generated_browser_subscription_recovers_authoritative_snapshot(tmp_path):
    manager = ConnectionManager()

    class BrowserFeed(Stack(BaseModel)):
        __tablename__ = "browser_feed"
        id: int
        revision: int

        @GET("snapshot")
        def snapshot(self) -> dict[str, int]:
            return {
                "revision": max(
                    (row.revision for row in Session.query(BrowserFeed).all()), default=0
                )
            }

        @POST("publish")
        async def publish(self, id, revision) -> dict[str, int]:
            Session.add(BrowserFeed(id=id, revision=revision))
            await Session.acommit()
            await manager.broadcast({"revision": revision}, "changes")
            return {"revision": revision}

        @POST("disconnect")
        async def disconnect(self) -> None:
            await manager.close_group("changes", code=1012)

        @WEBSOCKET("live", message_type=dict[str, int])
        async def live(self, websocket: WebSocketConnection):
            await websocket.accept()
            manager.connect(websocket, "changes")
            try:
                await websocket.ready()
                async for _ in websocket.iter_json():
                    pass
            finally:
                manager.disconnect(websocket, "changes")

    app = Stackemic(
        "browser-feed-e2e",
        mode="dev",
        stacks=[BrowserFeed],
        project_root=tmp_path,
        database=SQLite(str(tmp_path / "feed.db")),
        schema_management={"mode": "bootstrap"},
        prefix="/api",
        adapters=[StarletteAdapter()],
        policy_defaults={"auth": {"enabled": False}},
    )
    write_initial_revision(app)
    port = _free_port()
    page_directory = tmp_path / "page"
    page_directory.mkdir()
    server, thread = _start_server(_with_page(app.app, page_directory), port)
    root = Path(__file__).resolve().parents[4]
    runner = root / "packages/clients/typescript/tests/e2e/websocket/browser.mjs"
    try:
        result = subprocess.run(
            [
                "node",
                str(runner),
                app.project_key,
                f"http://127.0.0.1:{port}",
                str(page_directory),
            ],
            cwd=root / "packages/clients/typescript",
            env=os.environ.copy(),
            text=True,
            capture_output=True,
            timeout=60,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert "browser WebSocket SDK: PASS" in result.stdout
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        assert not thread.is_alive(), "WebSocket test server did not stop"
