from __future__ import annotations

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock, Timer

import anyio
import pytest
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.core.errors import RequestTimeoutError
from stackemic.tooling.testing.helpers import testing_database_for
from starlette.testclient import TestClient

from ._entrypoints import bind_mcp


class RouteResilienceSurface(Stack(BaseModel)):
    __tablename__ = "route_resilience_surfaces"

    value: str | None = None

    _counter_lock = Lock()
    _active = 0
    _maximum_active = 0
    _entered = Event()
    _release: Event | None = None

    @POST(
        "slow",
        resilience={"timeout_seconds": 0.01},
    )
    async def slow(self):
        await anyio.sleep(0.05)
        return "completed"

    @POST("timed-write", resilience={"timeout_seconds": 0.01})
    async def timed_write(self, value):
        Session.add(RouteResilienceSurface(value=value))
        await anyio.sleep(0.05)
        return value

    @POST("sync-slow", resilience={"timeout_seconds": 0.01})
    def sync_slow(self):
        time.sleep(0.05)
        return "late"

    @POST("sync-timed-write", resilience={"timeout_seconds": 0.01})
    def sync_timed_write(self, value):
        time.sleep(0.05)
        Session.add(RouteResilienceSurface(value=value))
        return value

    @GET("writes")
    def writes(self):
        return [row.value for row in Session.query(RouteResilienceSurface).all()]

    @POST(
        "limited",
        resilience={"timeout_seconds": 0.5, "max_concurrency": 1},
    )
    async def limited(self, label: str):
        with RouteResilienceSurface._counter_lock:
            RouteResilienceSurface._active += 1
            RouteResilienceSurface._maximum_active = max(
                RouteResilienceSurface._maximum_active,
                RouteResilienceSurface._active,
            )
            RouteResilienceSurface._entered.set()
        try:
            release = RouteResilienceSurface._release
            if release is None:
                await anyio.sleep(0.03)
            else:
                await anyio.to_thread.run_sync(release.wait)
            return label
        finally:
            with RouteResilienceSurface._counter_lock:
                RouteResilienceSurface._active -= 1


def _runtime() -> Stackemic:
    RouteResilienceSurface._active = 0
    RouteResilienceSurface._maximum_active = 0
    RouteResilienceSurface._entered = Event()
    RouteResilienceSurface._release = None
    bound_app = Stackemic(
        "route-resilience-enforcement",
        stacks=[RouteResilienceSurface],
        database=testing_database_for([RouteResilienceSurface]),
        adapters=[StarletteAdapter(), FastMCPAdapter()],
        plugins=[],
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    bind_mcp(bound_app, include=("RouteResilienceSurface.*",), access=False)
    return bound_app


def _path(runtime: Stackemic, method_name: str) -> str:
    return next(route.path for route in runtime.config.routes if route.method_name == method_name)


@pytest.mark.integration
def test_http_and_in_process_timeout_share_typed_contract() -> None:
    runtime = _runtime()
    slow_route = next(route for route in runtime.config.routes if route.method_name == "slow")

    with TestClient(runtime.app) as client:
        response = client.post(_path(runtime, "slow"))
        with pytest.raises(RequestTimeoutError) as raised:
            runtime.stack(RouteResilienceSurface).slow()

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "request_timeout"
    assert raised.value.code == "request_timeout"
    assert slow_route.options.policies["resilience"] == {
        "enabled": True,
        "timeout_seconds": 0.01,
    }


@pytest.mark.integration
def test_timed_out_write_rolls_back_and_never_commits_later() -> None:
    runtime = _runtime()

    with TestClient(runtime.app) as client:
        timed_out = client.post(_path(runtime, "timed_write"), json={"value": "late"})
        immediate = client.get(_path(runtime, "writes"))
        anyio.run(anyio.sleep, 0.06)
        later = client.get(_path(runtime, "writes"))

    assert timed_out.status_code == 503
    assert immediate.json() == []
    assert later.json() == []


@pytest.mark.integration
def test_sync_route_timeout_uses_same_http_and_in_process_contract() -> None:
    runtime = _runtime()

    with TestClient(runtime.app) as client:
        response = client.post(_path(runtime, "sync_slow"))
        with pytest.raises(RequestTimeoutError) as raised:
            runtime.stack(RouteResilienceSurface).sync_slow()

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "request_timeout"
    assert raised.value.code == "request_timeout"


@pytest.mark.integration
def test_sync_timeout_prevents_late_database_write() -> None:
    runtime = _runtime()

    with TestClient(runtime.app) as client:
        timed_out = client.post(
            _path(runtime, "sync_timed_write"),
            json={"value": "late-sync"},
        )
        anyio.run(anyio.sleep, 0.06)
        writes = client.get(_path(runtime, "writes"))

    assert timed_out.status_code == 503
    assert writes.json() == []


@pytest.mark.integration
def test_http_and_in_process_share_one_route_bulkhead() -> None:
    runtime = _runtime()

    with TestClient(runtime.app) as client, ThreadPoolExecutor(max_workers=1) as pool:
        http_call = pool.submit(
            client.post,
            _path(runtime, "limited"),
            json={"label": "http"},
        )
        in_process = runtime.stack(RouteResilienceSurface).limited(label="in-process")
        response = http_call.result(timeout=1)

    assert response.status_code == 201
    assert response.json() == "http"
    assert in_process == "in-process"
    assert RouteResilienceSurface._maximum_active == 1


@pytest.mark.integration
def test_lifespan_shutdown_drains_active_and_waiting_route_calls() -> None:
    runtime = _runtime()
    release = Event()
    RouteResilienceSurface._release = release

    with ThreadPoolExecutor(max_workers=2) as pool:
        with TestClient(runtime.app):
            first = pool.submit(
                runtime.stack(RouteResilienceSurface).limited,
                label="first",
            )
            assert RouteResilienceSurface._entered.wait(timeout=1)
            second = pool.submit(
                runtime.stack(RouteResilienceSurface).limited,
                label="second",
            )
            Timer(0.05, release.set).start()

        assert first.result(timeout=1) == "first"
        assert second.result(timeout=1) == "second"

    assert RouteResilienceSurface._active == 0
    assert RouteResilienceSurface._maximum_active == 1


@pytest.mark.integration
@pytest.mark.asyncio
async def test_fastmcp_timeout_and_concurrency_use_route_resilience() -> None:
    fastmcp = pytest.importorskip("fastmcp")
    runtime = _runtime()

    async with fastmcp.Client(runtime.outputs["fastmcp"].target.servers["default"]) as client:
        timeout = await client.call_tool_mcp("routeresiliencesurface_slow", {})
        first, second = await asyncio.gather(
            client.call_tool("routeresiliencesurface_limited", {"label": "first"}),
            client.call_tool("routeresiliencesurface_limited", {"label": "second"}),
        )

    assert timeout.isError is True
    assert timeout.structuredContent["detail"]["code"] == "request_timeout"
    assert first.content[0].text == "first"
    assert second.content[0].text == "second"
    assert RouteResilienceSurface._maximum_active == 1
