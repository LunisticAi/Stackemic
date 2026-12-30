"""The CORS headers that a browser frontend on another origin needs."""

from __future__ import annotations

from typing import Any

import pytest
from stackemic.runtime.http.cors import CORSMiddleware
from stackemic.runtime.http.middleware import apply_cors
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

FRONTEND = "https://app.example.com"


def _client(cors: dict[str, Any], **headers: str) -> TestClient:
    async def answer(_request: Any) -> PlainTextResponse:
        named = {name.replace("_", "-"): value for name, value in headers.items()}
        return PlainTextResponse("ok", headers=named)

    app = Starlette(routes=[Route("/", answer, methods=["GET", "POST"])])
    apply_cors(type("App", (), {"cors": {"allow_origins": [FRONTEND], **cors}})(), app)
    return TestClient(app)


def _names(response: Any, header: str) -> set[str]:
    return {name.strip().lower() for name in response.headers.get(header, "").split(",") if name}


def test_the_preflight_allows_the_headers_of_the_supported_clients() -> None:
    response = _client({}).options(
        "/", headers={"origin": FRONTEND, "access-control-request-method": "POST"}
    )
    assert response.status_code == 200
    assert {
        "authorization",
        "content-type",
        "x-api-key",
        "x-request-id",
        "idempotency-key",
        "last-event-id",
        "mcp-method",
        "mcp-name",
        "mcp-protocol-version",
        "mcp-session-id",
    } <= _names(response, "access-control-allow-headers")
    assert _names(response, "vary") == {"origin"}


def test_a_page_can_read_the_headers_that_its_client_uses() -> None:
    response = _client({}).get("/", headers={"origin": FRONTEND})
    assert {
        "content-disposition",
        "etag",
        "location",
        "mcp-session-id",
        "retry-after",
        "www-authenticate",
        "x-request-id",
    } == _names(response, "access-control-expose-headers")


def test_expose_headers_replaces_the_default() -> None:
    client = _client({"expose_headers": ["X-Total"]})
    response = client.get("/", headers={"origin": FRONTEND})
    assert _names(response, "access-control-expose-headers") == {"x-total"}
    none = _client({"expose_headers": []}).get("/", headers={"origin": FRONTEND})
    assert "access-control-expose-headers" not in none.headers


def test_one_origin_value_when_the_route_sets_its_own() -> None:
    client = _client({}, access_control_allow_origin="*", vary="Accept-Encoding")
    allowed = client.get("/", headers={"origin": FRONTEND})
    assert allowed.headers.get_list("access-control-allow-origin") == [FRONTEND]
    assert _names(allowed, "vary") == {"accept-encoding", "origin"}
    # The header of the route stays for an origin that the application does not name.
    other = client.get("/", headers={"origin": "https://other.example.com"})
    assert other.headers.get_list("access-control-allow-origin") == ["*"]


def test_a_cache_keeps_the_answers_of_origins_apart() -> None:
    client = _client({})
    for headers in ({}, {"origin": "https://other.example.com"}, {"origin": FRONTEND}):
        assert _names(client.get("/", headers=headers), "vary") == {"origin"}
    other = client.get("/", headers={"origin": "https://other.example.com"})
    assert "access-control-allow-origin" not in other.headers
    assert "access-control-expose-headers" not in other.headers


@pytest.mark.asyncio
async def test_other_scopes_pass_through() -> None:
    seen: list[str] = []

    async def app(scope: Any, _receive: Any, _send: Any) -> None:
        seen.append(scope["type"])

    middleware = CORSMiddleware(app, allow_origins=[FRONTEND])
    await middleware({"type": "websocket", "headers": []}, None, None)
    assert seen == ["websocket"]
