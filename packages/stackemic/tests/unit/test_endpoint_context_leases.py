from __future__ import annotations

from types import SimpleNamespace

import pytest
from stackemic.core.context.endpoint import EndpointContext
from stackemic.core.contracts.config import RouteOptions, RouteSpec, TypeInfo
from stackemic.runtime.leases import LeaseClient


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


def test_lease_without_a_network_task_raises() -> None:
    context = EndpointContext(app=SimpleNamespace(), request=None, route_spec=_route())
    with pytest.raises(RuntimeError, match="not running as a @network method"):
        context.lease


async def test_lease_returns_the_lease_of_the_running_network_task() -> None:
    client = LeaseClient(SimpleNamespace(network=None))
    lease = await client.acquire("network.x")
    context = EndpointContext(
        app=SimpleNamespace(leases=client), request=None, route_spec=_route(), _lease=lease
    )
    assert context.lease is lease
    assert context.leases is client


def test_leases_is_the_application_client_with_and_without_a_network() -> None:
    plain = SimpleNamespace(network=None)
    plain.leases = LeaseClient(plain)
    networked = SimpleNamespace(network=SimpleNamespace(lease_clock=lambda: 0.0))
    networked.leases = LeaseClient(networked)
    for app in (plain, networked):
        context = EndpointContext(app=app, request=None, route_spec=_route())
        assert context.leases is app.leases


def test_leases_without_an_application_client_raises() -> None:
    context = EndpointContext(app=SimpleNamespace(), request=None, route_spec=_route())
    with pytest.raises(RuntimeError, match="without an application lease API"):
        context.leases
