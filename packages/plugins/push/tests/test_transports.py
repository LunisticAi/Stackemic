"""Transports map every platform answer to one outcome."""

from __future__ import annotations

import json
import socket

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from stackemic.plugins.push import crypto, http
from stackemic.plugins.push.errors import PushPayloadTooLarge
from stackemic.plugins.push.limits import (
    APNS_RECORD_B64_MAX,
    FCM_RECORD_B64_MAX,
    WEBPUSH_BODY_MAX,
    check_size,
)
from stackemic.plugins.push.transports import (
    PushMessage,
    RelayTransport,
    WebPushTransport,
    transport_for,
)


def message(platform="apns", endpoint="token", record=b"r" * 40) -> PushMessage:
    return PushMessage(platform, endpoint, record, "notify", "chat.42", 60, "normal")


def serve(monkeypatch, handler):
    monkeypatch.setattr(http, "TRANSPORT_FACTORY", lambda: httpx.MockTransport(handler))


RELAY_STATUSES = [
    (202, "delivered", None),
    (410, "gone", None),
    (429, "retry", 5.0),
    (503, "retry", 5.0),
    (500, "retry", 5.0),
    (400, "failed", None),
    (401, "failed", None),
    (413, "failed", None),
]


@pytest.mark.parametrize(("status", "kind", "after"), RELAY_STATUSES)
async def test_the_relay_maps_each_status(monkeypatch, status, kind, after):
    serve(monkeypatch, lambda request: httpx.Response(status, headers={"Retry-After": "5"}))
    outcome = await RelayTransport("https://relay.test/", "secret").deliver(message())
    assert (outcome.kind, outcome.after_seconds) == (kind, after)
    assert outcome.status == status


async def test_a_relay_without_retry_after_waits_thirty_seconds(monkeypatch):
    serve(monkeypatch, lambda request: httpx.Response(503))
    outcome = await RelayTransport("https://relay.test", "secret").deliver(message())
    assert (outcome.kind, outcome.after_seconds) == ("retry", 30.0)


async def test_a_network_error_is_a_retry(monkeypatch):
    def handler(request):
        raise httpx.ConnectError("down")

    serve(monkeypatch, handler)
    outcome = await RelayTransport("https://relay.test", "secret").deliver(message())
    assert (outcome.kind, outcome.after_seconds) == ("retry", 30.0)


async def test_the_relay_body_has_exactly_the_contract_keys(monkeypatch):
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        seen["auth"] = request.headers["authorization"]
        seen["url"] = str(request.url)
        return httpx.Response(202)

    serve(monkeypatch, handler)
    await RelayTransport("https://relay.test/", "secret").deliver(message())
    assert set(seen["body"]) == {
        "platform",
        "endpoint",
        "record",
        "kind",
        "collapse_key",
        "ttl_seconds",
        "priority",
        "topic",
    }
    assert seen["auth"] == "Bearer secret"
    assert seen["url"] == "https://relay.test/v1/push"


WEBPUSH_STATUSES = [
    (201, "delivered"),
    (202, "delivered"),
    (404, "gone"),
    (410, "gone"),
    (429, "retry"),
    (503, "retry"),
    (400, "failed"),
    (403, "failed"),
]


def vapid():
    public, private = crypto.generate_vapid()
    return WebPushTransport(public, private, "mailto:ops@example.test")


@pytest.mark.parametrize(("status", "kind"), WEBPUSH_STATUSES)
async def test_webpush_maps_each_status(monkeypatch, status, kind):
    serve(monkeypatch, lambda request: httpx.Response(status))
    outcome = await vapid().deliver(message("webpush", "https://push.example.test/abc"))
    assert outcome.kind == kind


async def test_a_webpush_request_has_the_six_headers(monkeypatch):
    seen = {}

    def handler(request):
        seen.update(request.headers)
        seen["body"] = request.content
        return httpx.Response(201)

    serve(monkeypatch, handler)
    await vapid().deliver(message("webpush", "https://push.example.test/abc", b"record"))
    for name in ("content-encoding", "content-type", "ttl", "urgency", "topic", "authorization"):
        assert name in seen
    assert len(seen["topic"]) == 32
    assert seen["authorization"].startswith("vapid t=")
    assert seen["body"] == b"record"


async def test_webpush_refuses_a_private_literal_address(monkeypatch):
    serve(monkeypatch, lambda request: httpx.Response(201))
    outcome = await vapid().deliver(message("webpush", "https://127.0.0.1/abc"))
    assert (outcome.kind, outcome.reason) == ("failed", "private_address")


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "10.0.0.1", "169.254.169.254", "::1", "100.64.0.1", "::ffff:127.0.0.1"],
)
async def test_the_guard_refuses_private_addresses(monkeypatch, address):
    async def lookup(self, host, port, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    monkeypatch.setattr("asyncio.base_events.BaseEventLoop.getaddrinfo", lookup)
    with pytest.raises(ValueError, match="private"):
        await http.public_address("push.example.test")


async def test_the_guard_accepts_a_public_address(monkeypatch):
    async def lookup(self, host, port, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr("asyncio.base_events.BaseEventLoop.getaddrinfo", lookup)
    assert await http.public_address("push.example.test") == "93.184.216.34"


def test_check_size_has_the_limits_of_each_platform():
    check_size("webpush", b"x" * WEBPUSH_BODY_MAX)
    with pytest.raises(PushPayloadTooLarge) as raised:
        check_size("webpush", b"x" * (WEBPUSH_BODY_MAX + 1))
    assert (raised.value.platform, raised.value.limit) == ("webpush", WEBPUSH_BODY_MAX)
    for platform, limit in (("apns", APNS_RECORD_B64_MAX), ("fcm", FCM_RECORD_B64_MAX)):
        raw = limit // 4 * 3
        check_size(platform, b"x" * raw)
        with pytest.raises(PushPayloadTooLarge):
            check_size(platform, b"x" * (raw + 3))


def test_vapid_jwt_verifies_with_the_public_key():
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

    public, private = crypto.generate_vapid()
    token = crypto.vapid_jwt(private, "https://push.example.test", "mailto:a@b.test", 2_000_000_000)
    header, claims, signature = token.split(".")
    raw = crypto.unb64url(signature)
    key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), crypto.unb64url(public))
    key.verify(
        encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
        f"{header}.{claims}".encode(),
        ec.ECDSA(hashes.SHA256()),
    )
    assert json.loads(crypto.unb64url(claims))["aud"] == "https://push.example.test"


def test_transport_for_selects_the_documented_transport():
    relay = {"url": "https://relay.test", "credential": "c", "webpush": False}
    relay_webpush = {**relay, "webpush": True}
    vapid_setting = {"public": "p", "private": "k", "subject": "mailto:a@b.test"}
    assert isinstance(transport_for("apns", {"relay": relay}), RelayTransport)
    assert isinstance(transport_for("fcm", {"relay": relay}), RelayTransport)
    assert transport_for("apns", {"vapid": vapid_setting}) is None
    assert isinstance(transport_for("webpush", {"relay": relay_webpush}), RelayTransport)
    assert isinstance(
        transport_for("webpush", {"relay": relay, "vapid": vapid_setting}), WebPushTransport
    )
    assert transport_for("webpush", {"relay": relay}) is None
    assert transport_for("webpush", {}) is None
