from __future__ import annotations

from types import SimpleNamespace

import pytest
from stackemic.access import Access
from stackemic.core.context.endpoint import EndpointContext
from stackemic.core.contracts.config import RouteOptions, RouteSpec, TypeInfo
from stackemic.mesh import LocalNetwork, LocalTransport, Network
from stackemic.runtime.network import NetworkAPI, NetworkRuntime
from stackemic.runtime.network.api import BlobAPI, NetworkJobsAPI


def _route() -> RouteSpec:
    return RouteSpec(
        id="X:GET:/x",
        owner="X",
        path="/x",
        http_method="GET",
        method_name="x",
        type_info=TypeInfo(),
        options=RouteOptions(),
    )


def test_network_disabled_message() -> None:
    context = EndpointContext(app=SimpleNamespace(network=None), request=None, route_spec=_route())
    with pytest.raises(RuntimeError, match="Node network is disabled"):
        context.network


def test_network_enabled_returns_cached_api(tmp_path) -> None:
    pytest.importorskip("cryptography")
    config = Network(transport=LocalTransport(LocalNetwork()), roles=("client",))
    app = SimpleNamespace(
        name="app",
        access=Access(permissions=("client",)),
        files=SimpleNamespace(),
        database_runtime=SimpleNamespace(engine=None, session_local=None),
    )
    runtime = NetworkRuntime(
        app, config, key_dir=tmp_path, blob_dir=tmp_path / "blobs", node_seed=bytes(range(32))
    )
    context = EndpointContext(
        app=SimpleNamespace(network=runtime), request=None, route_spec=_route()
    )
    first, second = context.network, context.network
    assert first is second and isinstance(first, NetworkAPI)
    assert first.node_id == runtime.node_id
    assert isinstance(first.blobs, BlobAPI)
    assert first.blobs is second.blobs
    assert isinstance(first.jobs, NetworkJobsAPI)
    assert first.jobs is second.jobs


def test_peer_principal_carries_the_caller_certificate() -> None:
    pytest.importorskip("cryptography")
    import time

    from stackemic.mesh import PeerPrincipal
    from stackemic.mesh.certificates import issue_certificate
    from stackemic.mesh.identity import public_id
    from stackemic.runtime.network.rpc import peer_execution_request

    certificate = issue_certificate(
        network_seed=bytes([7]) * 32,
        node=public_id(bytes([8]) * 32),
        application="app",
        permissions=("client",),
        tenant=None,
        ttl_seconds=60.0,
        now=time.time(),
    )
    request = peer_execution_request(_route(), certificate, {})
    principal = request.transport_request.state.user
    assert isinstance(principal, PeerPrincipal)
    assert principal.certificate is certificate
    assert principal.node_id == certificate.node
