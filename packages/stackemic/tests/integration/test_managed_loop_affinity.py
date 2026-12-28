"""Every managed operation runs on the application resource loop.

The lifespan creates loop-bound resources (locks, events, clients). HTTP routes,
MCP tools, durable jobs, the private method invoker, and the in-process facade
must all use them from that same loop, whichever thread or loop the caller is on.
"""

from __future__ import annotations

import asyncio
import inspect
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import anyio
import pytest
from fastmcp import Client
from stackemic import GET, POST, BaseModel, JobsConfig, Stack, Stackemic, job, watch
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.core.session import Session
from stackemic.databases import SQLite
from stackemic.plugins.sdk import PluginContribution, PrivateMethodBinding
from starlette.testclient import TestClient

SEEN: dict[str, tuple[int, int]] = {}


def _mark(name: str) -> None:
    SEEN[name] = (threading.get_ident(), id(asyncio.get_running_loop()))


class LoopAffinityProbe(Stack(BaseModel)):
    __tablename__ = "loop_affinity_probes"

    @GET("route")
    async def route(self, label: str = "http_route") -> dict[str, Any]:
        _mark(label)
        return {"ok": True}

    @POST("enqueue")
    async def enqueue(self) -> dict[str, Any]:
        await self.jobs.aenqueue(LoopAffinityProbe.background, {}, idempotency_key="one")
        return {"ok": True}

    async def managed(self, label: str) -> dict[str, Any]:
        _mark(label)
        return {"ok": True}

    async def ticks(self, label: str) -> Any:
        _mark(label)
        yield 1
        yield 2

    @GET("consume")
    async def consume(self) -> dict[str, Any]:
        route_session = Session.get()
        stream = await LoopAffinityPlugin.invoker.invoke(
            LoopAffinityProbe.ticks, {"label": "consume_stream"}
        )
        items: list[Any] = []
        sessions: list[bool] = []
        async with stream:
            # A cancel scope around one item and work between items stay in this task.
            with anyio.move_on_after(5):
                items.append(await anext(stream))
            sessions.append(Session.get() is route_session)
            async for item in stream:
                items.append(item)
                sessions.append(Session.get() is route_session)
        return {"items": items, "route_session_between_items": sessions}

    @watch("watched.json")
    async def reload(self) -> None:
        _mark("watcher_callback")

    @job
    async def background(self) -> None:
        _mark("durable_job")
        async with self.job.finish("succeeded", "terminal:succeeded", {}):
            pass


class LoopAffinityPlugin:
    name = "loop_affinity_probe"
    invoker: Any = None

    def build(self, _ctx: Any) -> PluginContribution:
        return PluginContribution(
            lifespan=(self._lifespan,),
            private_method_bindings=(
                PrivateMethodBinding(
                    methods=(LoopAffinityProbe.managed, LoopAffinityProbe.ticks),
                    bind=self._bind,
                ),
            ),
        )

    def _bind(self, invoker: Any) -> None:
        LoopAffinityPlugin.invoker = invoker

    @asynccontextmanager
    async def _lifespan(self, _app: Any) -> Any:
        _mark("lifespan_resources")
        yield


def _app(tmp_path: Path) -> Stackemic:
    app = Stackemic(
        "managed-loop-affinity",
        stacks=(LoopAffinityProbe,),
        database=SQLite(str(tmp_path / "loops.db")),
        schema_management={"mode": "bootstrap"},
        jobs=JobsConfig(),
        adapters=(StarletteAdapter(), FastMCPAdapter()),
        plugins=(LoopAffinityPlugin(),),
        policy_defaults={"auth": {"enabled": False, "required": False}},
        project_root=tmp_path,
        mode="dev",
    )
    return app


def _in_thread(call: Any) -> Any:
    outcome: dict[str, Any] = {}

    def target() -> None:
        try:
            outcome["value"] = call()
        except BaseException as exc:  # pragma: no cover - re-raised below
            outcome["error"] = exc

    thread = threading.Thread(target=target)
    thread.start()
    thread.join(timeout=30)
    assert not thread.is_alive()
    if "error" in outcome:
        raise outcome["error"]
    return outcome.get("value")


@pytest.mark.integration
def test_every_managed_entry_point_runs_on_the_application_resource_loop(
    tmp_path: Path,
) -> None:
    SEEN.clear()
    app = _app(tmp_path)
    server = app.fastmcp.server("loops", endpoints=["LoopAffinityProbe.route"], access="inherit")

    with TestClient(app.app) as client:
        invoker = LoopAffinityPlugin.invoker
        assert client.get("/loop_affinity_probes/route").status_code == 200
        assert client.post("/loop_affinity_probes/enqueue").status_code == 201

        async def call_tool() -> None:
            async with Client(server) as mcp:
                await mcp.call_tool("loopaffinityprobe_route", {"label": "mcp_tool"})

        async def drain_stream() -> list[Any]:
            stream = await invoker.invoke(LoopAffinityProbe.ticks, {"label": "stream"})
            async with stream:
                return [item async for item in stream]

        # Callers on the resource loop itself.
        client.portal.call(lambda: invoker.invoke(LoopAffinityProbe.managed, {"label": "invoke"}))
        client.portal.call(lambda: app.astack(LoopAffinityProbe).route(label="astack"))
        assert client.portal.call(drain_stream) == [1, 2]

        # Callers on another event loop.
        _in_thread(lambda: asyncio.run(call_tool()))
        _in_thread(
            lambda: asyncio.run(
                invoker.invoke(LoopAffinityProbe.managed, {"label": "invoke_foreign_loop"})
            )
        )
        _in_thread(
            lambda: asyncio.run(app.astack(LoopAffinityProbe).route(label="astack_foreign_loop"))
        )

        # Synchronous callers on another thread.
        _in_thread(lambda: invoker.run(LoopAffinityProbe.managed, {"label": "run_thread"}))
        _in_thread(lambda: app.stack(LoopAffinityProbe).route(label="stack_thread"))

        def drain_sync_stream() -> list[Any]:
            with invoker.run(LoopAffinityProbe.ticks, {"label": "stream_thread"}) as stream:
                return list(stream)

        assert _in_thread(drain_sync_stream) == [1, 2]

        for _ in range(100):
            if "durable_job" in SEEN:
                break
            time.sleep(0.05)

    resource = SEEN.pop("lifespan_resources")
    expected = {
        "http_route",
        "durable_job",
        "mcp_tool",
        "invoke",
        "astack",
        "stream",
        "invoke_foreign_loop",
        "astack_foreign_loop",
        "run_thread",
        "stack_thread",
        "stream_thread",
    }
    assert set(SEEN) == expected
    assert {name: where for name, where in SEEN.items() if where != resource} == {}


@pytest.mark.integration
def test_synchronous_managed_call_on_the_resource_loop_is_refused(tmp_path: Path) -> None:
    app = _app(tmp_path)

    with TestClient(app.app) as client:
        invoker = LoopAffinityPlugin.invoker

        async def blocking_call_on_resource_loop() -> Any:
            return invoker.run(LoopAffinityProbe.managed, {"label": "refused"})

        with pytest.raises(RuntimeError, match="cannot run on the application resource loop"):
            client.portal.call(blocking_call_on_resource_loop)


@pytest.mark.integration
def test_stream_consumer_keeps_its_own_scope_between_items(tmp_path: Path) -> None:
    SEEN.clear()
    app = _app(tmp_path)

    with TestClient(app.app) as client:
        response = client.get("/loop_affinity_probes/consume")

    assert response.status_code == 200
    assert response.json() == {"items": [1, 2], "route_session_between_items": [True, True]}


@pytest.mark.integration
def test_watcher_change_seen_on_the_resource_loop_runs_its_callback(tmp_path: Path) -> None:
    SEEN.clear()
    watched = tmp_path / "watched.json"
    watched.write_text('{"version": 1}', encoding="utf-8")
    app = _app(tmp_path)

    with TestClient(app.app) as client:

        async def change_and_refresh() -> None:
            watched.write_text('{"version": 2, "changed": true}', encoding="utf-8")
            app._watcher_registry.poll_all()
            for _ in range(200):
                if "watcher_callback" in SEEN:
                    return
                await asyncio.sleep(0.01)

        client.portal.call(change_and_refresh)

    resource = SEEN["lifespan_resources"]
    assert SEEN.get("watcher_callback") == resource


@pytest.mark.integration
def test_dispatch_blocks_off_the_resource_loop_and_defers_on_it(tmp_path: Path) -> None:
    SEEN.clear()
    app = _app(tmp_path)
    managed = app._managed_execution

    with TestClient(app.app) as client:
        assert _in_thread(
            lambda: managed.dispatch_callable(LoopAffinityProbe.route, {"label": "dispatch_thread"})
        ) == {"ok": True}

        async def on_resource_loop() -> Any:
            pending = managed.dispatch_callable(LoopAffinityProbe.route, {"label": "dispatch_loop"})
            assert inspect.isawaitable(pending)
            return await pending

        assert client.portal.call(on_resource_loop) == {"ok": True}

    resource = SEEN["lifespan_resources"]
    assert SEEN["dispatch_thread"] == SEEN["dispatch_loop"] == resource
