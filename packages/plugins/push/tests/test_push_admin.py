"""The admin routes: relay, VAPID rotation and status."""

from __future__ import annotations

import pytest

pytest.importorskip("cryptography")

import httpx
from stackemic.errors import PermissionDeniedError
from stackemic.plugins.push import Push, PushAdmin

from packages.plugins.push.tests.cluster import PushCluster
from packages.plugins.push.tests.keys import ReceiverKeys
from packages.plugins.push.tests.test_push_send import OPERATOR, Mock, _count, register
from packages.stackemic.tests.integration._network_helpers import eventually


def admin_routes(cluster, name="admin"):
    return cluster.apps[name].apps.push.astack(PushAdmin, principal=OPERATOR)


async def test_a_non_admin_data_node_is_refused_on_each_route(tmp_path):
    cluster = PushCluster(tmp_path)
    async with cluster.started():
        routes = admin_routes(cluster, "b")
        with pytest.raises(PermissionDeniedError):
            await routes.configure_relay(url="https://relay.test", credential="c")
        with pytest.raises(PermissionDeniedError):
            await routes.rotate_vapid(subject="mailto:a@b.test")
        with pytest.raises(PermissionDeniedError):
            await routes.status()


async def test_configure_relay_never_answers_the_credential(tmp_path):
    cluster = PushCluster(tmp_path)
    async with cluster.started():
        answer = await admin_routes(cluster).configure_relay(
            url="https://relay.test", credential="very-secret", webpush=True
        )
        assert answer == {"url": "https://relay.test", "webpush": True}
        await eventually(
            lambda: _count(cluster.apps["b"], "stackemic_push_settings") == 1, timeout=10
        )


async def test_rotate_vapid_deletes_webpush_rows_and_replicates_the_key(tmp_path):
    cluster = PushCluster(tmp_path, light=("c", "d"))
    async with cluster.started():
        await register(cluster, "c", "b", ReceiverKeys(), endpoint="https://push.example.test/c")
        await register(cluster, "d", "b", ReceiverKeys(), platform="fcm", endpoint="token")
        await eventually(
            lambda: _count(cluster.apps["admin"], "stackemic_push_registrations") == 2, timeout=10
        )
        answer = await admin_routes(cluster).rotate_vapid(subject="mailto:ops@example.test")
        assert answer["removed_registrations"] == 1
        await eventually(
            lambda: _count(cluster.apps["b"], "stackemic_push_registrations") == 1, timeout=10
        )
        await eventually(
            lambda: _count(cluster.apps["b"], "stackemic_push_settings") == 1, timeout=10
        )
        key = await cluster.apps["c"].network.api.call(cluster.node_id("b"), Push.vapid_key, {})
        assert key == {"public_key": answer["public_key"]}


async def test_status_reports_missing_relay_and_a_failing_health_probe(tmp_path, monkeypatch):
    mock = Mock(monkeypatch, lambda request: httpx.Response(503))
    cluster = PushCluster(tmp_path)
    async with cluster.started():
        await register(cluster, "c", "b", ReceiverKeys(), platform="apns", endpoint="token")
        await eventually(
            lambda: _count(cluster.apps["admin"], "stackemic_push_registrations") == 1, timeout=10
        )
        status = await admin_routes(cluster).status()
        assert status["push.relay"] == {"needed": True, "configured": False, "healthy": None}
        assert status["push.registrations"] == {"apns": 1, "fcm": 0, "webpush": 0}
        assert status["push.vapid"] == {"configured": False}
        await admin_routes(cluster).configure_relay(url="https://relay.test", credential="c")
        status = await admin_routes(cluster).status()
        assert status["push.relay"] == {"needed": True, "configured": True, "healthy": False}
        assert [item.url.path for item in mock.requests] == ["/v1/health"]


async def test_a_setting_written_on_a_member_does_not_reach_the_admin(tmp_path):
    from stackemic.plugins.push import PushSetting

    cluster = PushCluster(tmp_path)
    async with cluster.started():
        with cluster.apps["b"].database_runtime.session_local() as session:
            session.add(PushSetting(id="relay", value="{}", updated_at=1.0))
            session.commit()
        await eventually(lambda: _count(cluster.apps["b"], "stackemic_push_settings") == 1)
        import asyncio

        await asyncio.sleep(1.5)
        assert _count(cluster.apps["admin"], "stackemic_push_settings") == 0
