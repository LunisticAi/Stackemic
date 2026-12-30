"""Light members register their push endpoint on a full member; the row replicates."""

from __future__ import annotations

import time

import pytest

pytest.importorskip("cryptography")

from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from stackemic.mesh import Certificate, PeerCallError
from stackemic.plugins.push import Push

from packages.plugins.push.tests.cluster import PushCluster
from packages.plugins.push.tests.keys import ReceiverKeys
from packages.stackemic.tests.integration._network_helpers import eventually


def rows(app) -> dict[str, dict]:
    for attempt in range(50):
        try:
            with app.database_runtime.engine.connect() as connection:
                result = connection.execute(text("select * from stackemic_push_registrations"))
                return {row["id"]: dict(row) for row in result.mappings()}
        except OperationalError:
            time.sleep(0.1)
    raise AssertionError("the database stayed locked")


async def register(cluster, light: str, full: str, keys: ReceiverKeys, **fields):
    app = cluster.apps[light]
    payload = keys.registration(**fields)
    return await app.network.api.call(cluster.node_id(full), Push.register, payload)


async def test_a_member_registers_itself_through_a_full_member(tmp_path):
    cluster = PushCluster(tmp_path)
    async with cluster.started():
        keys = ReceiverKeys()
        answer = await register(cluster, "c", "b", keys, label="phone")
        assert answer == {"node_id": cluster.node_id("c"), "platform": "webpush"}
        row = rows(cluster.apps["b"])[cluster.node_id("c")]
        assert row["label"] == "phone"
        assert Certificate.from_json(row["certificate"]).node == cluster.node_id("c")
        await eventually(lambda: cluster.node_id("c") in rows(cluster.apps["admin"]), timeout=20)


async def test_a_new_registration_replaces_the_row_and_unregister_deletes_it(tmp_path):
    cluster = PushCluster(tmp_path)
    async with cluster.started():
        keys = ReceiverKeys()
        await register(cluster, "c", "b", keys, endpoint="https://push.example.test/one")
        await register(cluster, "c", "b", keys, endpoint="https://push.example.test/two")
        assert rows(cluster.apps["b"])[cluster.node_id("c")]["endpoint"].endswith("/two")
        answer = await cluster.apps["c"].network.api.call(cluster.node_id("b"), Push.unregister, {})
        assert answer == {"removed": True}
        assert cluster.node_id("c") not in rows(cluster.apps["b"])


async def test_vapid_key_is_none_before_the_admin_sets_one(tmp_path):
    cluster = PushCluster(tmp_path)
    async with cluster.started():
        answer = await cluster.apps["c"].network.api.call(cluster.node_id("b"), Push.vapid_key, {})
        assert answer == {"public_key": None}


async def test_register_has_no_node_argument(tmp_path):
    cluster = PushCluster(tmp_path)
    async with cluster.started():
        payload = ReceiverKeys().registration(node_id=cluster.node_id("admin"))
        with pytest.raises(PeerCallError):
            await cluster.apps["c"].network.api.call(cluster.node_id("b"), Push.register, payload)
        assert rows(cluster.apps["b"]) == {}


CASES = {
    "http endpoint": {"endpoint": "http://push.example.test/x"},
    "long webpush endpoint": {"endpoint": "https://push.example.test/" + "a" * 2100},
    "long apns token": {"platform": "apns", "endpoint": "t" * 4097},
    "empty token": {"platform": "fcm", "endpoint": ""},
    "unknown platform": {"platform": "sms"},
    "short p256dh": {"p256dh": "AQID"},
    "short auth": {"auth": "AQID"},
    "long label": {"label": "x" * 129},
}


@pytest.mark.parametrize("case", sorted(CASES))
async def test_register_refuses_bad_input(tmp_path, case):
    cluster = PushCluster(tmp_path)
    async with cluster.started():
        keys = ReceiverKeys()
        payload = {**keys.registration(), **CASES[case]}
        with pytest.raises(PeerCallError) as raised:
            await cluster.apps["c"].network.api.call(cluster.node_id("b"), Push.register, payload)
        assert raised.value.status in (400, 422), (case, raised.value.status)
        assert rows(cluster.apps["b"]) == {}


async def test_register_on_a_node_without_data_is_refused(tmp_path):
    cluster = PushCluster(tmp_path, light=("c", "d"))
    async with cluster.started():
        with pytest.raises(PeerCallError) as raised:
            await register(cluster, "c", "d", ReceiverKeys())
        assert raised.value.status == 403


async def test_last_writer_wins_through_two_full_members(tmp_path):
    cluster = PushCluster(tmp_path, full=("b", "e"))
    async with cluster.started():
        keys = ReceiverKeys()
        await register(cluster, "c", "b", keys, endpoint="https://push.example.test/x")
        await eventually(lambda: cluster.node_id("c") in rows(cluster.apps["e"]), timeout=20)
        await register(cluster, "c", "e", keys, endpoint="https://push.example.test/y")
        for name in ("admin", "b", "e"):
            await eventually(
                lambda name=name: (
                    rows(cluster.apps[name])
                    .get(cluster.node_id("c"), {})
                    .get("endpoint", "")
                    .endswith("/y")
                ),
                timeout=20,
            )


async def test_a_member_cannot_register_for_another_node(tmp_path):
    cluster = PushCluster(tmp_path, light=("c", "d"))
    async with cluster.started():
        await register(cluster, "c", "b", ReceiverKeys())
        assert set(rows(cluster.apps["b"])) == {cluster.node_id("c")}


async def test_register_refuses_a_caller_that_is_not_a_peer(tmp_path):
    import httpx

    cluster = PushCluster(tmp_path)
    async with cluster.started():
        transport = httpx.ASGITransport(app=cluster.apps["b"].app)
        async with httpx.AsyncClient(transport=transport, base_url="http://node") as client:
            response = await client.post(
                "/apps/push/push/register", json=ReceiverKeys().registration()
            )
        assert response.status_code == 403, response.text
        assert rows(cluster.apps["b"]) == {}
