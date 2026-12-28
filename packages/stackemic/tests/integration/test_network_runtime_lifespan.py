from __future__ import annotations

import asyncio
import threading

import pytest

pytest.importorskip("cryptography")

from stackemic import JobsConfig
from stackemic import workers as workers_module
from stackemic.access import Access
from stackemic.mesh import (
    BlobRef,
    LocalNetwork,
    MembershipError,
    NetworkConfigError,
    NetworkError,
    NetworkNotRunningError,
)
from stackemic.mesh.certificates import Certificate
from stackemic.mesh.identity import CERTIFICATE_FILE
from stackemic.runtime.boot.app.lifespan import build_lifespan_context
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed
from stackemic.runtime.network import membership

from ._network_helpers import make_app, make_network, new_network_seed, provision


def build(tmp_path, **kwargs):
    network = kwargs.pop("network", None) or make_network(LocalNetwork())
    app = make_app(tmp_path, "node", network=network, **kwargs)
    return app


async def test_start_then_stop_with_local_transport(tmp_path):
    app = build(tmp_path)
    provision(app, new_network_seed())
    assert app.network.api.running is False
    async with build_lifespan_context(app)(app.app):
        assert app.network.peers.endpoint is not None
        assert app.network.api.running is True
        assert [view.state for view in app.network.api.nodes()] == ["self"]
        assert app.network.api.membership.state == "member"
    assert app.network.peers.endpoint is None
    assert app.network.api.running is False
    app.database_runtime.engine.dispose()


async def test_cli_worker_lifespan_does_not_start_the_network(tmp_path, monkeypatch):
    # The runtime generation owns the node; a CLI worker command must not join it.
    monkeypatch.setattr(workers_module, "_worker", None)
    app = build(tmp_path)
    provision(app, new_network_seed())
    workers_module._enter_worker(workers_module.WorkerInfo("cli", None, None))
    async with build_lifespan_context(app)(app.app):
        assert app.network.peers.endpoint is None
        api = app.network.api
        assert api.running is False
        assert len(api.node_id) == 64
        refusals = {
            "nodes": lambda: api.nodes(),
            "membership": lambda: api.membership,
            "stack": lambda: api.stack(api.node_id, object),
            "open_stream": lambda: api.open_stream(api.node_id, print),
            "forward": lambda: api.forward(api.node_id, "service"),
            "blobs.has": lambda: api.blobs.has("0" * 64),
            "blobs.path": lambda: api.blobs.path("0" * 64),
            "blobs.holders": lambda: api.blobs.holders("0" * 64),
            "blobs.read_collection": lambda: api.blobs.read_collection(
                BlobRef(sha256="0" * 64, size=0)
            ),
        }
        for name, refused in refusals.items():
            with pytest.raises(NetworkNotRunningError, match="runtime service") as raised:
                refused()
            assert raised.value.code == "network_not_running", name
            assert isinstance(raised.value, NetworkError)
        for coroutine in (
            api.call(api.node_id, print),
            api.blobs.put(b"data"),
            api.blobs.fetch(BlobRef(sha256="0" * 64, size=0)),
            api.blobs.pin("0" * 64),
            api.blobs.delete("0" * 64),
        ):
            with pytest.raises(NetworkNotRunningError, match="CLI worker"):
                await coroutine
    app.database_runtime.engine.dispose()


async def test_network_stops_before_jobs(tmp_path):
    app = build(tmp_path, jobs=JobsConfig())
    provision(app, new_network_seed())
    order: list[str] = []
    real_network_stop, real_jobs_stop = app.network.stop, app.jobs.stop

    async def network_stop():
        order.append("network")
        await real_network_stop()

    async def jobs_stop():
        order.append("jobs")
        await real_jobs_stop()

    app.network.stop = network_stop
    app.jobs.stop = jobs_stop
    async with build_lifespan_context(app)(app.app):
        pass
    assert order.index("network") < order.index("jobs")
    app.database_runtime.engine.dispose()


async def test_lazy_jobs_with_queues_fail_startup(tmp_path, monkeypatch):
    app = build(
        tmp_path,
        jobs=JobsConfig(),
        network=make_network(
            LocalNetwork(), roles=("runner",), queues=("runner",), job_permissions=("client",)
        ),
    )
    provision(app, new_network_seed())
    monkeypatch.setattr(
        "stackemic.runtime.serve.execution.services.endpoint_service_is_lazy",
        lambda *args, **kwargs: True,
    )
    with pytest.raises(RuntimeError, match="require eager durable jobs"):
        async with build_lifespan_context(app)(app.app):
            pass
    app.database_runtime.engine.dispose()


async def test_the_dispatch_expiry_tick_runs_off_the_event_loop(tmp_path, monkeypatch):
    # The tick is one write transaction per heartbeat. It waits on the database lock, so on the
    # event loop it would stop every session of the node while it waits.
    app = build(tmp_path)
    provision(app, new_network_seed())
    loop_thread = threading.get_ident()
    threads: list[int] = []
    expire = app.network.dispatch.expire

    def recording_expire(**kwargs):
        threads.append(threading.get_ident())
        return expire(**kwargs)

    monkeypatch.setattr(app.network.dispatch, "expire", recording_expire)
    async with build_lifespan_context(app)(app.app):
        for _ in range(200):
            if threads:
                break
            await asyncio.sleep(0.02)
    app.database_runtime.engine.dispose()
    assert threads
    assert loop_thread not in threads


async def test_undeclared_network_roles_fail_at_construction(tmp_path):
    with pytest.raises(NetworkConfigError, match="network.roles"):
        build(tmp_path, network=make_network(LocalNetwork(), roles=("builder",)))


async def test_a_role_in_network_roles_expands_to_its_permissions(tmp_path):
    access = Access(permissions=("client", "runner"), roles={"worker": ("client", "runner")})
    app = build(
        tmp_path,
        access=access,
        network=make_network(LocalNetwork(), roles=("admin", "worker")),
    )
    initialize_managed_schema_if_needed(app)
    membership.init_network(app)
    text = (app.network.key_dir / CERTIFICATE_FILE).read_text()
    assert Certificate.from_json(text).permissions == ("admin", "client", "runner")
    app.database_runtime.engine.dispose()


async def test_a_node_without_the_admin_permission_cannot_init_the_network(tmp_path):
    app = build(tmp_path)
    initialize_managed_schema_if_needed(app)
    with pytest.raises(MembershipError, match="admin permission"):
        membership.init_network(app)
    app.database_runtime.engine.dispose()
