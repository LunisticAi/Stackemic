"""Send and clear: eligibility, encryption, durable local jobs, retries."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from types import SimpleNamespace

import httpx
import pytest

pytest.importorskip("cryptography")

from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from stackemic.plugins.push import (
    Push,
    PushAdmin,
    PushPayloadTooLarge,
    PushRegistration,
    http,
)
from stackemic.runtime.network import membership

from packages.plugins.push.tests.cluster import PushCluster, Sender
from packages.plugins.push.tests.keys import ReceiverKeys
from packages.stackemic.tests.integration._network_helpers import eventually

RELAY = "https://relay.test"
CREDENTIAL = "relay-credential-xyz"


class Mock:
    """A recording relay or Web Push service."""

    def __init__(self, monkeypatch, handler=None):
        self.requests: list[httpx.Request] = []
        self.handler = handler or (lambda request: httpx.Response(202))
        monkeypatch.setattr(http, "TRANSPORT_FACTORY", lambda: httpx.MockTransport(self._serve))

    def _serve(self, request):
        self.requests.append(request)
        return self.handler(request)

    def bodies(self):
        return [json.loads(item.content) for item in self.requests if item.method == "POST"]


OPERATOR = SimpleNamespace(
    id="operator", granted=("push.admin",), is_superuser=False, is_active=True
)


async def configure(cluster, *, webpush=False):
    admin = cluster.apps["admin"]
    await admin.apps.push.astack(PushAdmin, principal=OPERATOR).configure_relay(
        url=RELAY, credential=CREDENTIAL, webpush=webpush
    )


async def wait_for_settings(cluster, *names):
    for name in names:
        await eventually(
            lambda name=name: _count(cluster.apps[name], "stackemic_push_settings") >= 1, timeout=10
        )


def _expire_sends(app):
    for attempt in range(50):
        try:
            with app.database_runtime.engine.begin() as connection:
                connection.execute(text("update stackemic_push_sends set expires_at = 0"))
            return
        except OperationalError:
            time.sleep(0.1)
    raise AssertionError("the database stayed locked")


def _count(app, table):
    for attempt in range(50):
        try:
            with app.database_runtime.engine.connect() as connection:
                return connection.execute(text(f"select count(*) from {table}")).scalar()
        except OperationalError:
            time.sleep(0.1)
    raise AssertionError("the database stayed locked")


async def register(cluster, light, full, keys, **fields):
    return await cluster.apps[light].network.api.call(
        cluster.node_id(full), Push.register, keys.registration(**fields)
    )


async def notify(cluster, node, targets, payload, **options):
    options.setdefault("collapse_key", "chat.42")
    options.setdefault("idempotency_key", "send-1")
    options.setdefault("ttl_seconds", 60)
    return (
        await cluster.apps[node].astack(Sender).notify(targets=targets, payload=payload, **options)
    )


async def test_send_from_another_full_member_reaches_the_relay_once(tmp_path, monkeypatch):
    mock = Mock(monkeypatch)
    cluster = PushCluster(tmp_path, full=("b", "e"))
    async with cluster.started():
        await configure(cluster)
        await wait_for_settings(cluster, "b", "e")
        keys = ReceiverKeys()
        await register(cluster, "c", "b", keys, platform="apns", endpoint="token-1")
        await eventually(lambda: _count(cluster.apps["e"], "stackemic_push_registrations") == 1)
        receipt = await notify(cluster, "e", [cluster.node_id("c")], {"t": "New message"})
        assert receipt.enqueued == (cluster.node_id("c"),)
        await eventually(lambda: len(mock.bodies()) == 1, timeout=20)
        body = mock.bodies()[0]
        assert (body["platform"], body["endpoint"], body["kind"]) == ("apns", "token-1", "notify")
        envelope = json.loads(keys.decrypt(body["record"]))
        assert envelope["data"] == {"t": "New message"} and envelope["tag"] == "chat.42"
        await asyncio.sleep(0.5)
        assert len(mock.bodies()) == 1


async def test_send_reaches_a_webpush_endpoint_once(tmp_path, monkeypatch):
    mock = Mock(monkeypatch)
    cluster = PushCluster(tmp_path, full=("b",))
    async with cluster.started():
        answer = (
            await cluster.apps["admin"]
            .apps.push.astack(PushAdmin, principal=OPERATOR)
            .rotate_vapid(subject="mailto:ops@example.test")
        )
        await wait_for_settings(cluster, "b")
        keys = ReceiverKeys()
        await register(cluster, "c", "b", keys, endpoint="https://push.example.test/abc")
        key = await cluster.apps["c"].network.api.call(cluster.node_id("b"), Push.vapid_key, {})
        assert key == {"public_key": answer["public_key"]}
        await notify(cluster, "b", "all", {"t": "hello"})
        await eventually(lambda: len(mock.requests) == 1, timeout=20)
        request = mock.requests[0]
        assert str(request.url) == "https://push.example.test/abc"
        assert request.headers["content-encoding"] == "aes128gcm"
        envelope = json.loads(crypto_decrypt(keys, request.content))
        assert envelope["data"] == {"t": "hello"}


def crypto_decrypt(keys, record: bytes) -> bytes:
    from stackemic.plugins.push import crypto

    return crypto.decrypt_record(record, keys.private, keys.auth)


async def test_a_repeated_idempotency_key_reports_duplicate(tmp_path, monkeypatch):
    mock = Mock(monkeypatch)
    cluster = PushCluster(tmp_path)
    async with cluster.started():
        await configure(cluster)
        await wait_for_settings(cluster, "b")
        await register(cluster, "c", "b", ReceiverKeys(), platform="fcm", endpoint="token")
        first = await notify(cluster, "b", "all", {"n": 1})
        second = await notify(cluster, "b", "all", {"n": 1})
        assert first.enqueued == (cluster.node_id("c"),)
        assert second.enqueued == () and second.skipped[0].reason == "duplicate"
        await eventually(lambda: len(mock.bodies()) >= 1, timeout=20)
        await asyncio.sleep(0.5)
        assert len(mock.bodies()) == 1


async def test_a_key_reused_after_its_window_sends_again(tmp_path, monkeypatch):
    mock = Mock(monkeypatch)
    cluster = PushCluster(tmp_path)
    async with cluster.started():
        await configure(cluster)
        await wait_for_settings(cluster, "b")
        await register(cluster, "c", "b", ReceiverKeys(), platform="fcm", endpoint="token")
        await notify(cluster, "b", "all", {"n": 1})
        await eventually(lambda: len(mock.bodies()) == 1, timeout=20)
        await asyncio.to_thread(_expire_sends, cluster.apps["b"])
        second = await notify(cluster, "b", "all", {"n": 2})
        assert second.enqueued == (cluster.node_id("c"),)
        await eventually(lambda: len(mock.bodies()) == 2, timeout=20)


async def test_a_pending_job_delivers_after_a_restart(tmp_path, monkeypatch):
    answers = iter([httpx.Response(503, headers={"Retry-After": "1"})])
    mock = Mock(monkeypatch, lambda request: next(answers, httpx.Response(202)))
    cluster = PushCluster(tmp_path)
    async with cluster.started():
        await configure(cluster)
        await wait_for_settings(cluster, "b")
        await register(cluster, "c", "b", ReceiverKeys(), platform="fcm", endpoint="token")
        await notify(cluster, "b", "all", {"n": 1}, ttl_seconds=120)
        await eventually(lambda: len(mock.requests) == 1, timeout=20)
        await cluster.restart("b")
        await eventually(lambda: len(mock.requests) >= 2, timeout=30)
        await asyncio.sleep(1.5)
        assert len(mock.requests) == 2


async def test_clear_sends_one_clear_message_per_platform(tmp_path, monkeypatch):
    mock = Mock(monkeypatch)
    cluster = PushCluster(tmp_path, light=("c", "d", "f"))
    async with cluster.started():
        await configure(cluster)
        await (
            cluster.apps["admin"]
            .apps.push.astack(PushAdmin, principal=OPERATOR)
            .rotate_vapid(subject="mailto:ops@example.test")
        )
        await wait_for_settings(cluster, "b")
        keys = {name: ReceiverKeys() for name in ("c", "d", "f")}
        await register(cluster, "c", "b", keys["c"], platform="apns", endpoint="apns-token")
        await register(cluster, "d", "b", keys["d"], platform="fcm", endpoint="fcm-token")
        await register(cluster, "f", "b", keys["f"], endpoint="https://push.example.test/f")
        receipt = (
            await cluster.apps["b"]
            .astack(Sender)
            .clear(targets="all", collapse_key="chat.42", idempotency_key="clear-1")
        )
        assert len(receipt.enqueued) == 3
        await eventually(lambda: len(mock.requests) == 3, timeout=30)
        for request in mock.requests:
            if request.url.host == "relay.test":
                body = json.loads(request.content)
                assert body["kind"] == "clear" and body["collapse_key"] == "chat.42"
                plain = keys["c" if body["platform"] == "apns" else "d"].decrypt(body["record"])
            else:
                plain = crypto_decrypt(keys["f"], request.content)
            envelope = json.loads(plain)
            assert (envelope["kind"], envelope["tag"]) == ("clear", "chat.42")


async def test_a_revoked_member_is_not_eligible(tmp_path, monkeypatch):
    mock = Mock(monkeypatch)
    cluster = PushCluster(tmp_path)
    async with cluster.started():
        await configure(cluster)
        await wait_for_settings(cluster, "b")
        await register(cluster, "c", "b", ReceiverKeys(), platform="fcm", endpoint="token")
        await eventually(lambda: _count(cluster.apps["admin"], "stackemic_push_registrations") == 1)
        await asyncio.to_thread(membership.revoke, cluster.apps["admin"], cluster.node_id("c"), "t")
        await cluster.apps["admin"].network.revocations_changed()
        await eventually(
            lambda: cluster.node_id("c") in cluster.apps["b"].network.revocations()[0], timeout=10
        )
        receipt = await notify(cluster, "b", [cluster.node_id("c")], {"n": 1})
        assert receipt.enqueued == ()
        assert [(item.node_id, item.reason) for item in receipt.skipped] == [
            (cluster.node_id("c"), "not_eligible")
        ]
        await asyncio.sleep(0.5)
        assert mock.requests == []


async def test_a_superseded_certificate_is_not_eligible(tmp_path, monkeypatch):
    from packages.stackemic.tests.integration._network_helpers import revoke_directly

    Mock(monkeypatch)
    cluster = PushCluster(tmp_path)
    async with cluster.started():
        await register(cluster, "c", "b", ReceiverKeys(), platform="fcm", endpoint="token")
        await asyncio.to_thread(
            revoke_directly,
            cluster.apps["admin"],
            cluster.node_id("c"),
            issued_before=time.time() + 1,
        )
        await cluster.apps["admin"].network.revocations_changed()
        await eventually(
            lambda: cluster.node_id("c") in cluster.apps["b"].network.revocations()[1], timeout=10
        )
        receipt = await notify(cluster, "b", "all", {"n": 1})
        assert receipt.skipped[0].reason == "not_eligible" and receipt.enqueued == ()


async def test_a_certificate_without_the_push_permission_is_not_eligible(tmp_path, monkeypatch):
    from packages.stackemic.tests.integration._network_helpers import certificate_for

    Mock(monkeypatch)
    cluster = PushCluster(tmp_path)
    async with cluster.started():
        await register(cluster, "c", "b", ReceiverKeys(), platform="fcm", endpoint="token")
        node = cluster.node_id("c")
        stale = certificate_for(
            node,
            application=cluster.apps["b"].network.application,
            permissions=("client",),
            network_seed=cluster.seed,
        ).to_json()

        def store_stale_certificate() -> None:
            with cluster.apps["b"].database_runtime.session_local() as session:
                session.get(PushRegistration, node).certificate = stale
                session.commit()

        await asyncio.to_thread(store_stale_certificate)
        receipt = await notify(cluster, "b", [node], {"n": 1})
        assert receipt.skipped[0].reason == "not_eligible"


async def test_gone_deletes_the_registration(tmp_path, monkeypatch):
    Mock(monkeypatch, lambda request: httpx.Response(410))
    cluster = PushCluster(tmp_path)
    async with cluster.started():
        await configure(cluster)
        await wait_for_settings(cluster, "b")
        await register(cluster, "c", "b", ReceiverKeys(), platform="fcm", endpoint="token")
        await notify(cluster, "b", "all", {"n": 1})
        await eventually(
            lambda: _count(cluster.apps["b"], "stackemic_push_registrations") == 0, timeout=20
        )


async def test_gone_for_an_old_endpoint_keeps_the_new_registration(tmp_path, monkeypatch):
    seen = []

    def handler(request):
        seen.append(json.loads(request.content)["endpoint"])
        return (
            httpx.Response(503, headers={"Retry-After": "1"})
            if len(seen) == 1
            else httpx.Response(410)
        )

    Mock(monkeypatch, handler)
    cluster = PushCluster(tmp_path)
    async with cluster.started():
        await configure(cluster)
        await wait_for_settings(cluster, "b")
        keys = ReceiverKeys()
        await register(cluster, "c", "b", keys, platform="fcm", endpoint="old-token")
        await notify(cluster, "b", "all", {"n": 1}, ttl_seconds=120)
        await eventually(lambda: len(seen) == 1, timeout=20)
        await register(cluster, "c", "b", keys, platform="fcm", endpoint="new-token")
        await asyncio.sleep(2.5)
        assert _count(cluster.apps["b"], "stackemic_push_registrations") == 1


async def test_429_retries_after_the_retry_after_delay(tmp_path, monkeypatch):
    times = []

    def handler(request):
        times.append(time.monotonic())
        return (
            httpx.Response(429, headers={"Retry-After": "1"})
            if len(times) == 1
            else httpx.Response(202)
        )

    Mock(monkeypatch, handler)
    cluster = PushCluster(tmp_path)
    async with cluster.started():
        await configure(cluster)
        await wait_for_settings(cluster, "b")
        await register(cluster, "c", "b", ReceiverKeys(), platform="fcm", endpoint="token")
        await notify(cluster, "b", "all", {"n": 1}, ttl_seconds=120)
        await eventually(lambda: len(times) == 2, timeout=15)
        assert times[1] - times[0] >= 0.9


async def test_400_does_not_retry(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="stackemic.plugins.push")
    mock = Mock(monkeypatch, lambda request: httpx.Response(400))
    cluster = PushCluster(tmp_path)
    async with cluster.started():
        await configure(cluster)
        await wait_for_settings(cluster, "b")
        await register(cluster, "c", "b", ReceiverKeys(), platform="fcm", endpoint="token")
        await notify(cluster, "b", "all", {"n": 1})
        await eventually(lambda: len(mock.requests) == 1, timeout=20)
        await asyncio.sleep(1.5)
        assert len(mock.requests) == 1
        await eventually(
            lambda: any(
                "push delivery result=failed" in item.getMessage() for item in caplog.records
            ),
            timeout=10,
        )


async def test_retries_stop_at_the_ttl(tmp_path, monkeypatch):
    mock = Mock(monkeypatch, lambda request: httpx.Response(503, headers={"Retry-After": "1"}))
    cluster = PushCluster(tmp_path)
    async with cluster.started():
        await configure(cluster)
        await wait_for_settings(cluster, "b")
        await register(cluster, "c", "b", ReceiverKeys(), platform="fcm", endpoint="token")
        await notify(cluster, "b", "all", {"n": 1}, ttl_seconds=2)
        await asyncio.sleep(4)
        assert 1 <= len(mock.requests) <= 2


async def test_an_oversized_payload_is_refused_with_platform_and_limit(tmp_path, monkeypatch):
    mock = Mock(monkeypatch)
    cluster = PushCluster(tmp_path)
    async with cluster.started():
        await register(cluster, "c", "b", ReceiverKeys(), platform="apns", endpoint="token")
        with pytest.raises(PushPayloadTooLarge) as raised:
            await notify(cluster, "b", "all", {"text": "x" * 5000})
        assert raised.value.platform == "apns" and raised.value.limit == 3840
        assert _count(cluster.apps["b"], "stackemic_push_sends") == 0
        await asyncio.sleep(0.3)
        assert mock.requests == []


async def test_delivery_logs_hold_no_secret(tmp_path, monkeypatch, caplog):
    mock = Mock(monkeypatch)
    caplog.set_level(logging.DEBUG)
    cluster = PushCluster(tmp_path)
    async with cluster.started():
        await configure(cluster)
        await wait_for_settings(cluster, "b")
        keys = ReceiverKeys()
        await register(cluster, "c", "b", keys, platform="fcm", endpoint="secret-device-token")
        await notify(cluster, "b", "all", {"text": "secret-payload-text"})
        await eventually(lambda: len(mock.bodies()) == 1, timeout=20)
        record = mock.bodies()[0]["record"]
    text_logged = "\n".join(item.getMessage() for item in caplog.records)
    for secret in (
        "secret-payload-text",
        "secret-device-token",
        keys.p256dh,
        keys.auth,
        CREDENTIAL,
        record,
    ):
        assert secret not in text_logged
    assert "push attempt" in text_logged
