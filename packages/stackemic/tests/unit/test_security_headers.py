"""The secure_headers plugin sends one fixed, documented set of headers."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from stackemic.runtime.http.security_headers import (
    DEFAULT_CONTENT_SECURITY_POLICY,
    HSTS_VALUE,
    SecureHeaders,
    SecureHeadersMiddleware,
)

BASE_HEADERS = {
    "x-content-type-options": "nosniff",
    "referrer-policy": "strict-origin-when-cross-origin",
    "permissions-policy": "geolocation=(), microphone=(), camera=()",
    "x-frame-options": "DENY",
    "cross-origin-opener-policy": "same-origin",
    "cross-origin-resource-policy": "same-origin",
}


def _app(headers: list[tuple[bytes, bytes]] | None = None) -> Any:
    async def app(scope: Any, receive: Any, send: Any) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/plain"), *(headers or [])],
            }
        )
        await send({"type": "http.response.body", "body": b"ok"})

    return app


async def _send(middleware: SecureHeadersMiddleware) -> list[tuple[str, str]]:
    sent: list[tuple[str, str]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request"}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            sent.extend(
                (name.decode().lower(), value.decode()) for name, value in message["headers"]
            )

    await middleware({"type": "http", "method": "GET", "path": "/", "headers": []}, receive, send)
    return sent


def _security(sent: list[tuple[str, str]]) -> dict[str, str]:
    return {name: value for name, value in sent if name != "content-type"}


@pytest.mark.asyncio
async def test_middleware_sends_exactly_the_documented_headers() -> None:
    sent = await _send(SecureHeadersMiddleware(_app()))

    assert _security(sent) == BASE_HEADERS
    assert len(sent) == len(BASE_HEADERS) + 1


@pytest.mark.asyncio
async def test_middleware_sends_no_server_header() -> None:
    sent = await _send(
        SecureHeadersMiddleware(_app(), enable_hsts=True, csp_policy="default-src 'self'")
    )

    assert "server" not in {name for name, _ in sent}


@pytest.mark.asyncio
async def test_hsts_and_csp_are_added_only_when_configured() -> None:
    sent = await _send(
        SecureHeadersMiddleware(_app(), enable_hsts=True, csp_policy="default-src 'self'")
    )

    assert _security(sent) == {
        **BASE_HEADERS,
        "strict-transport-security": HSTS_VALUE,
        "content-security-policy": "default-src 'self'",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["same-origin", "same-site", "cross-origin"])
async def test_cross_origin_resource_policy_takes_an_explicit_value(value: str) -> None:
    sent = await _send(SecureHeadersMiddleware(_app(), cross_origin_resource_policy=value))

    assert _security(sent)["cross-origin-resource-policy"] == value


@pytest.mark.asyncio
async def test_none_leaves_a_cross_origin_header_out() -> None:
    sent = await _send(
        SecureHeadersMiddleware(
            _app(), cross_origin_resource_policy=None, cross_origin_opener_policy=None
        )
    )

    names = {name for name, _ in sent}
    assert "cross-origin-resource-policy" not in names
    assert "cross-origin-opener-policy" not in names


@pytest.mark.parametrize(
    "options",
    [
        {"cross_origin_resource_policy": "anyone"},
        {"cross_origin_opener_policy": "cross-origin"},
    ],
)
def test_invalid_cross_origin_values_are_refused(options: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="must be one of"):
        SecureHeadersMiddleware(_app(), **options)


@pytest.mark.asyncio
async def test_a_header_that_the_response_already_has_is_kept_once() -> None:
    app = _app([(b"Cross-Origin-Resource-Policy", b"cross-origin")])
    sent = await _send(SecureHeadersMiddleware(app))

    values = [value for name, value in sent if name == "cross-origin-resource-policy"]
    assert values == ["cross-origin"]


@pytest.mark.asyncio
async def test_non_http_scopes_pass_through_unchanged() -> None:
    called: list[str] = []

    async def ws_app(scope: Any, receive: Any, send: Any) -> None:
        called.append(scope["type"])

    async def noop(*_: Any) -> Any:
        return None

    await SecureHeadersMiddleware(ws_app)({"type": "websocket", "path": "/ws"}, noop, noop)

    assert called == ["websocket"]


def _plugin_options(plugin: SecureHeaders, cors: Any) -> dict[str, Any]:
    contribution = plugin.build(SimpleNamespace(app=SimpleNamespace(cors=cors)))  # type: ignore[arg-type]
    ((middleware, options),) = contribution.middlewares
    assert middleware is SecureHeadersMiddleware
    return dict(options)


def test_plugin_defaults_without_cors() -> None:
    assert _plugin_options(SecureHeaders(), False) == {
        "enable_hsts": True,
        "csp_policy": DEFAULT_CONTENT_SECURITY_POLICY,
        "cross_origin_opener_policy": "same-origin",
        "cross_origin_resource_policy": "same-origin",
    }


def test_plugin_allows_cross_origin_resources_when_cors_has_origins() -> None:
    options = _plugin_options(SecureHeaders(), {"allow_origins": ["http://localhost:3000"]})

    assert options["cross_origin_resource_policy"] == "cross-origin"


def test_plugin_option_overrides_the_value_from_cors() -> None:
    plugin = SecureHeaders({"cross_origin_resource_policy": "same-site", "enable_hsts": False})
    options = _plugin_options(plugin, {"allow_origins": ["http://localhost:3000"]})

    assert options["cross_origin_resource_policy"] == "same-site"
    assert options["enable_hsts"] is False


def test_plugin_refuses_an_unknown_option() -> None:
    with pytest.raises(TypeError, match="unknown option 'x_frame_options'"):
        SecureHeaders({"x_frame_options": "SAMEORIGIN"})


def test_plugin_refuses_an_invalid_value_when_it_is_created() -> None:
    with pytest.raises(ValueError, match="must be one of"):
        SecureHeaders({"cross_origin_resource_policy": "anyone"})
