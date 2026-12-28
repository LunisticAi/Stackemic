from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from stackemic.adapters.sdk.mounts import mount_application
from stackemic.adapters.sdk.runtime_asgi import RuntimeASGIApp
from starlette.applications import Starlette
from starlette.testclient import TestClient


async def _echo(scope: dict[str, Any], receive: Any, send: Any) -> None:
    body = f"{scope.get('root_path', '')}|{scope['path']}".encode()
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-type", b"text/plain")],
        }
    )
    await send({"type": "http.response.body", "body": body})


@pytest.fixture(params=[Starlette, FastAPI, RuntimeASGIApp])
def host(request: pytest.FixtureRequest) -> Any:
    app = request.param()
    mount_application(app, "/mcp/x", _echo)
    return app


@pytest.mark.parametrize("path", ["/mcp/x", "/mcp/x/"])
def test_the_mount_path_serves_the_app_without_a_redirect(host: Any, path: str) -> None:
    response = TestClient(host).post(path, follow_redirects=False)

    assert response.status_code == 200
    assert "location" not in response.headers
    assert response.text == "/mcp/x|/mcp/x/"


def test_a_longer_name_is_not_the_mount(host: Any) -> None:
    assert TestClient(host).get("/mcp/xy", follow_redirects=False).status_code == 404


def test_an_outer_root_path_stays_in_front(host: Any) -> None:
    client = TestClient(host, root_path="/proxy")

    response = client.get("/proxy/mcp/x", follow_redirects=False)

    assert response.status_code == 200
    assert response.text == "/proxy/mcp/x|/proxy/mcp/x/"
